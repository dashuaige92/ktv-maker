import shutil
import argparse
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import batch
import interleaved
import ktv
import utaten


FONT = Path(ktv.__file__).parent / "fonts/ZenOldMincho-Black.ttf"
SONG = ("[00:00.00]<00:00.20>｜夜空《よぞら》<00:01.00>に<00:01.50>｜星《ほし》<00:02.30>\n"
        "[00:02.50]だって朝が来る\n[00:05.00]")


class TestGuides(unittest.TestCase):
    def test_language_and_classic(self):
        self.assertTrue(interleaved.japanese_song(ktv.parse_lrc(SONG)))
        for text in ("[00:00.00]星光照亮天空", "[00:00.00]Sing with me"):
            self.assertFalse(interleaved.japanese_song(ktv.parse_lrc(text)))
        ass = ktv.make_ass(ktv.parse_lrc(SONG), FONT)
        self.assertNotIn("Dialogue: 3,", ass)
        self.assertIn(",780)", ass)

    def test_reading_uses_base_interval_and_own_width(self):
        cues = ktv.parse_lrc("[00:01.00]<00:01.00>あ｜夜空《そら》へ<00:05.00>")
        for guides in (None, interleaved.Guides(model=None)):
            ass = ktv.make_ass(cues, FONT, guides=guides)
            red = {line.split("}")[-1]: line for line in ass.splitlines()
                   if line.startswith("Dialogue: 1,")}
            for text in ("そら", "夜", "空"):
                self.assertIn(r"\t(1750,3750,", red[text])
            self.assertEqual(red["夜"].split(r"\clip", 1)[1].split("}")[0],
                             red["空"].split(r"\clip", 1)[1].split("}")[0])
            self.assertNotEqual(red["そら"].split(r"\clip", 1)[1].split("}")[0],
                                red["夜"].split(r"\clip", 1)[1].split("}")[0])
            self.assertIn(r"\t(750,1750,", red["あ"])
            self.assertIn(r"\t(3750,4750,", red["へ"])
            self.assertEqual(cues[0].segments[0][:2], (1000, 5000))

    def test_lead_at_row_boundary(self):
        self.assertEqual(ktv.sweep_clip(100, [(1000, 1500, 200)], 1000),
                         r"\clip(100,0,150,1080)\t(0,250,\clip(100,0,200,1080))")
        self.assertEqual(ktv.sweep_clip(100, [(0, 100, 200)], 0),
                         r"\clip(100,0,200,1080)")

    def test_row_positions_timing_and_comment(self):
        guides = interleaved.Guides({"夜空に星": "Stars in the sky"}, model=None)
        ass = ktv.make_ass(ktv.parse_lrc(SONG), FONT, guides=guides)
        self.assertIn(r"\pos(120,449)", ass)
        self.assertIn(r"\an6\pos(1800,774)", ass)
        self.assertIn(r"\fs" + str(guides.romaji_size) + r"\fscx", ass)
        self.assertIn(",655)", ass)
        self.assertIn(",980)", ass)
        self.assertIn(r"\t(0,750,", ass)
        self.assertEqual(guides.rows[0]["segments"][-1][:2], [1500, 2300])
        self.assertIn("Stars in the sky\n夜空に星", guides.comment())
        self.assertNotIn("《", guides.comment())
        self.assertIn("datte", guides.rows[1]["romaji"].replace(" ", ""))

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_rendered_long_guides_fit_both_margins(self):
        from PIL import Image
        guides = interleaved.Guides(model=None)
        line = "Wide road " * 9 + "home"
        cue = ktv.parse_lrc(f"[00:00.00]{line}\n[00:03.00]")[0]
        guides.rows = [dict(english=line, segments=[[0, 3000, line]])] * 2
        ass = ktv.STYLE.format(font="Arial")
        for index in range(2):
            ass += "\n".join(guides.events(index, cue, set(), "0:00:00.00", "0:00:03.00", 0)) + "\n"
        with TemporaryDirectory() as tmp:
            Path(tmp, "test.ass").write_text(ass, encoding="utf8")
            pixels = subprocess.check_output(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi",
                "-i", "color=black:s=1920x1080", "-vf", "ass=test.ass",
                "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"], cwd=tmp)
        image = Image.frombytes("L", (1920, 1080), pixels)
        for y in (449, 510, 774, 835):
            left, _, right, _ = image.crop((0, y-20, 1920, y+20)).getbbox()
            self.assertGreaterEqual(left, 110)
            self.assertLessEqual(right, 1810)
            self.assertGreater(right-left, 1530)

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_short_final_segment_is_visible_before_row_replacement(self):
        from PIL import Image
        cues = ktv.parse_lrc("[00:00.00]<00:00.00>Blue <00:00.99>sky<00:01.00>\n"
                             "[00:01.00]Rain\n[00:02.00]Clouds\n[00:03.00]")
        guides = interleaved.Guides(model=None)
        ass = ktv.make_ass(cues, FONT, guides=guides)
        self.assertEqual(guides.rows[0]["segments"][-1][:2], [990, 1000])
        self.assertIn("Dialogue: 2,0:00:00.00,0:00:01.10,", ass)
        self.assertIn("Dialogue: 2,0:00:01.10,", ass)
        with TemporaryDirectory() as tmp:
            Path(tmp, "test.ass").write_text(ass, encoding="utf8")
            pixels = subprocess.check_output(["ffmpeg", "-nostdin", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=black:s=1920x1080:r=30",
                "-vf", "setpts=PTS+31,ass=test.ass,crop=1920:80:0:410",
                "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], cwd=tmp)
        frame = Image.frombytes("RGB", (1920, 80), pixels)
        self.assertGreater(frame.getchannel("R").getextrema()[1], 220)
        self.assertLess(frame.getchannel("G").getextrema()[1], 200)

    def test_repeated_and_wrapped_rows(self):
        line = "青い空を見上げて歩こう" * 2
        cues = ktv.parse_lrc(f"[00:00.00]{line}\n[00:06.00]{line}\n[00:12.00]")
        guides = interleaved.Guides(model=None)
        ktv.make_ass(cues, FONT, guides=guides)
        self.assertGreater(len(guides.rows), 2)
        self.assertEqual("".join(r["original"] for r in guides.rows), line * 2)
        self.assertEqual(len(guides.rows), len(guides.comment().split("\n\n")))

    def test_translate_only_missing_unique_rows(self):
        cues = ktv.parse_lrc("[00:00.00]夜だ\n[00:02.00]夜だ\n[00:04.00]朝だ\n[00:06.00]Hello")
        guides = interleaved.Guides({"夜だ": "Night"})
        with patch.object(interleaved, "translate", return_value={"朝だ": "Morning"}) as translate:
            guides.prepare(cues)
            translate.assert_called_once_with(["夜だ", "夜だ", "朝だ", "Hello"], ["朝だ"], {"夜だ": "Night"})
        self.assertEqual(guides.comment().count("Night"), 2)
        self.assertEqual(guides.comment().count("Hello"), 1)
        self.assertIn("Morning", guides.comment())

    def test_invalid_ass_and_backing(self):
        cues = ktv.parse_lrc("[00:00.00]青い空\n[00:02.00](はい)\n[00:04.00]")
        with self.assertRaises(ValueError):
            interleaved.Guides({"青い空": r"{\pos(1,1)}"}, model=None).prepare(cues)
        guides = interleaved.Guides(model=None)
        ass = ktv.make_ass(cues, FONT, guides=guides)
        self.assertFalse(any("Dialogue: 3," in line and ",774)" in line for line in ass.splitlines()))

    def test_mixed_backing_keeps_lead_sweep(self):
        cue = ktv.parse_lrc("[00:00.00]歌う (はい) 歌う\n[00:04.00]")[0]
        backing = ktv.backing_units(ktv.lyric_units(cue.segments[0][2]))
        parts = interleaved.sweep_parts([[0, 4000, "utau (hai) utau"]], cue, backing)
        self.assertEqual(list(parts), [(0, 2000, "utau ", True), (2000, 2000, "(hai)", False),
                                       (2000, 4000, " utau", True)])

    def test_replay_does_not_call_intake(self):
        with TemporaryDirectory() as folder:
            job = Path(folder)
            lyric = job / "song.lrc"
            lyric.write_text(SONG, encoding="utf8")
            audio = job / "demo.wav"
            audio.touch()
            with patch.object(batch, "run", return_value=str(job / "karaoke.mp4")) as run:
                result = batch.replay("abcdefghijk", {"lyrics": lyric, "backing": audio}, job)
                self.assertEqual(result["status"], "rendered")
                run.assert_called_once()
                self.assertEqual(run.call_args.args[0].name, "ktv.py")

    def test_intro_separates_cover_from_background(self):
        from PIL import Image
        with TemporaryDirectory() as folder:
            source, bg, art = [Path(folder) / name for name in ("source.png", "bg.png", "art.png")]
            Image.new("RGB", (500, 500), "white").save(source)
            for guides, height in ((False, 634), (True, 374)):
                ktv.cover_backdrop(source, bg, interleaved=guides, foreground_path=art)
                with Image.open(bg) as image:
                    self.assertLess(max(image.getpixel((960, 200))), 150)
                with Image.open(art) as image:
                    self.assertEqual(image.size, (height, height))
                    self.assertEqual(image.getpixel((0, 0)), (255, 255, 255))

    def test_symbol_readings_survive_transfer_and_guide_timing(self):
        markup = ('ここから<ruby>2<rt>に</rt>☆<rt>ほし</rt></ruby>'
                  '<span class="ruby"><span class="rb">ABC</span><span class="rt">えび</span></span>')
        source = "[00:00.00]ここから\n[00:01.00]<00:01.00>２<00:02.00>☆<00:03.00>ABC<00:04.00>"
        page = f'<div class="hiragana">{markup}</div>'
        result, count, coverage = utaten.transfer(source, page)
        self.assertEqual((count, coverage), (3, 1))
        self.assertEqual(utaten.transfer(result, page)[0], result)
        cue = ktv.parse_lrc(result)[1]
        self.assertTrue(interleaved.japanese_song([cue]))
        guides = interleaved.Guides(model=None)
        guides.prepare([cue])
        self.assertEqual(guides.rows[0]["original"], "２☆ABC")
        self.assertEqual([(a, b, part.strip()) for a, b, part in guides.rows[0]["segments"]],
                         [(1000, 2000, "ni"), (2000, 3000, "hoshi"), (3000, 4000, "ebi")])
        self.assertIn("hoshi", guides.comment())
        self.assertNotIn("ほし", utaten.transfer(source.replace("☆", "★"), page)[0])

    def test_explicit_reading_precedes_number_heuristic(self):
        def spell(text):
            return "".join(interleaved.romanize(ktv.Cue(0, 1000, [(0, 1000, text)])))
        self.assertEqual(spell("｜1《わん》番"), "wanban")
        self.assertEqual(spell("12☆ABC"), "12☆ABC")
        self.assertEqual(spell("｜☆《ほし》"), "hoshi")

    def test_intro_timeline(self):
        cues = ktv.video_cues("[offset:100]\n" + SONG, 30)
        self.assertEqual(cues[0].start, 3100)
        self.assertEqual(cues[0].segments[0][:2], (3300, 4100))
        self.assertEqual(cues[-1].end, 8100)
        self.assertEqual(ktv.video_cues("[00:00.00]hello", 4)[0].end, 7000)
        ass = ktv.make_ass(cues, FONT)
        self.assertEqual(ktv.end_screen_window(ass, 33), {"start_seconds": 13, "end_seconds": 33})
        card = ktv.intro_ass("Night", "Singer", FONT, True)
        self.assertIn(r"\fad(150,500)", card)
        self.assertIn("0:00:02.40", card)
        self.assertEqual(ktv.CARD_END_MS + ktv.ART_FADE_MS, ktv.INTRO_MS)

    def test_encode_retry_and_cache(self):
        with TemporaryDirectory() as folder:
            job = Path(folder)
            lyric = job / "song.lrc"
            lyric.write_text(SONG, encoding="utf8")
            audio = job / "demo.wav"
            audio.write_bytes(b"mock audio")
            translations = job / "translations.json"
            translations.write_text(json.dumps({"夜空に星": "Sky", "だって朝が来る": "Morning"}))
            args = argparse.Namespace(lyrics=lyric, audio=audio, work_dir=job, background=None,
                                      cover=None, background_library=None, font_file=FONT, font=None,
                                      translations=translations)
            with patch.object(ktv, "audio_duration", return_value=5), patch.object(subprocess, "run") as encode:
                encode.side_effect = subprocess.CalledProcessError(1, "ffmpeg")
                with self.assertRaises(subprocess.CalledProcessError):
                    ktv.render(args)
                self.assertFalse(list(job.rglob("karaoke.mp4")))
                encode.side_effect = lambda cmd, **kw: (kw["cwd"] / "karaoke.mp4").write_bytes(b"render")
                video = ktv.render(args)
                self.assertEqual(ktv.render(args), video)
                self.assertEqual(encode.call_count, 2)
                self.assertIn("adelay=3000:all=1", encode.call_args.args[0])
                args.title = "New title"
                self.assertNotEqual(ktv.render(args), video)
                args.title = None
                self.assertIn("Morning", video.with_name("comment.txt").read_text(encoding="utf8"))
                translations.write_text(json.dumps({"夜空に星": "Sky", "だって朝が来る": "Dawn"}))
                self.assertNotEqual(ktv.render(args), video)
