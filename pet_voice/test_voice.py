"""Offline tests. No models, CUDA, audio device, browser or external services."""

import asyncio
import base64
import io
import json
import unittest
import wave

import numpy as np
from fastapi import HTTPException

from .engine_types import Clip, Interrupted, encode_wave
from .server import Desktop, Input
from .turns import (
    MAX_PIECE, MAX_SEGMENTS, MAX_TURN, Turn,
    denoise_hf, merge_short_pieces, mouth_track, polish_pcm, speech_rms, split_text,
)


def setUpModule():
    """Keep app shutdown in tests from deleting the real expanded model."""
    from unittest.mock import patch
    from . import server

    cleanup = patch.object(server, "cleanup_compact_safetensors")
    cleanup.start()
    unittest.addModuleCleanup(cleanup.stop)


class SplitTests(unittest.TestCase):
    def test_keep_complete_clause(self):
        text = "今日はいい天気だから、駅の近くのパン屋さんまで、一緒に散歩に行こうよ。"
        self.assertEqual(split_text(text, True), ([text], ""))
        turn = Turn()
        for c in text:
            turn.feed(c, False)
        self.assertEqual(list(turn.pending), [text])

    def test_reported_speech(self):
        text = "彼は「明日も来る？」って聞いてくれたよ。"
        self.assertEqual(split_text(text, True), ([text], ""))

    def test_basic(self):
        result = split_text("  「おかえり！」今日も3.14時間。\nよく頑張ったね")
        self.assertEqual(result, (["「おかえり！」", "今日も3.14時間。"], "よく頑張ったね"))

    def test_force_flush(self):
        self.assertEqual(split_text("えっ！？　うん", True), (["えっ！？", "うん"], ""))

    def test_long_text(self):
        text = "明日は早起きして、" + "楽しみだね" * 90
        segments, rest = split_text(text, True)
        self.assertEqual(rest, "")
        self.assertEqual("".join(segments), text)
        self.assertLessEqual(max(map(len, segments)), MAX_PIECE)
        self.assertTrue(segments[0].endswith("、"))

    def test_bad_input_does_not_change_turn(self):
        for bad in ("!", "あ" * (MAX_TURN + 1), "あ。" * (MAX_SEGMENTS + 1), "[tag]あ", "<img>"):
            turn = Turn()
            with self.assertRaises(ValueError):
                turn.feed(bad, True)
            self.assertFalse(turn.pending)
            self.assertEqual(turn.length, 0)
            self.assertFalse(turn.final)

    def test_partial(self):
        turn = Turn()
        for c in "おはよう！お疲れさま。今日は":
            turn.feed(c, False)
        self.assertEqual(list(turn.pending), ["おはよう！", "お疲れさま。"])
        self.assertEqual(turn.buffer, "今日は")
        turn.feed("いい天気", True)
        self.assertEqual(turn.pending[-1], "今日はいい天気")
        with self.assertRaises(ValueError):
            turn.feed("続き", True)

    def test_validation(self):
        self.assertIsNone(Input().steps)
        self.assertEqual(Input(engine="rust", steps=60).steps, 60)
        self.assertEqual(Input(engine="cpu", steps=16).steps, 16)
        for body in (dict(steps=15), dict(engine="rust", steps=16), dict(engine="cpu", steps=60),
                     dict(steps="20"), dict(steps=True), dict(emotion="x"),
                     dict(seed=-1), dict(lora_adapter="../other")):
            with self.assertRaises(ValueError):
                Input(**body)


class AudioTests(unittest.TestCase):
    def test_pause_accounts_for_existing_silence(self):
        from .turns import join_pause
        wav, _ = encode_wave(np.r_[np.zeros(2400), np.ones(4800)*.1], 48000)
        self.assertEqual(join_pause("いいね。", 7200, wav, 48000), wav)
        joined = join_pause("いいね。", 4800, wav, 48000)
        self.assertEqual(joined[44:], bytes(2400*2) + wav[44:])
        with wave.open(io.BytesIO(joined)) as f:
            self.assertEqual(f.getnframes(),9600)

    def test_mouth(self):
        data = np.concatenate([np.zeros(960), np.ones(960) * 2.5, np.zeros(960 * 9)])
        wav, peak = encode_wave(data, 48000)
        self.assertEqual(peak, 2.5)
        with wave.open(io.BytesIO(wav), "rb") as f:
            self.assertEqual(f.getnframes(), len(data))
            self.assertEqual(f.getnchannels(), 1)
            self.assertEqual(f.getframerate(), 48000)
        values = mouth_track(wav)
        self.assertEqual(len(values), 11)
        self.assertEqual(values[0], 0)
        self.assertGreater(values[1], 0.65)
        self.assertLess(values[-1], 0.01)

    def test_merge_short_dialogue_on_final_without_seed(self):
        text = "コンコンキーツネ！白上フブキだよ！今日はどんな一日だった？"
        self.assertEqual(merge_short_pieces(split_text(text, True)[0]), [text])
        turn = Turn()
        turn.feed(text, True)
        self.assertEqual(list(turn.pending), [text])
        seeded = Turn(seed=100)
        seeded.feed(text, True)
        self.assertEqual(len(seeded.pending), 3)
        streaming = Turn()
        streaming.feed(text, False)
        self.assertEqual(len(streaming.pending), 3)

    def test_polish_pcm_trims_fades_and_levels(self):
        rate = 48000
        # 250 ms dead head + 200 ms loud tone + 250 ms dead tail
        tone = np.sin(np.linspace(0, 2 * np.pi * 220 * 0.2, rate // 5)) * 0.25
        wav, _ = encode_wave(np.r_[np.zeros(rate // 4), tone, np.zeros(rate // 4)], rate)
        polished = polish_pcm(wav[44:], rate, target_rms=0.08)
        samples = np.frombuffer(polished, dtype="<i2").astype("float32") / 32768.0
        # Excessive dead margins should be trimmed (original 700 ms -> ~310 ms)
        self.assertLess(len(samples), int(rate * 0.4))
        # Edges should fade smoothly to near zero
        self.assertLess(abs(float(samples[0])), 0.002)
        self.assertLess(abs(float(samples[-1])), 0.002)
        # Leveling moves RMS toward target within the clamped 0.7x..1.4x range
        self.assertLess(speech_rms(polished, rate), speech_rms(wav[44:], rate))
        self.assertAlmostEqual(speech_rms(polished, rate), speech_rms(wav[44:], rate) * 0.7, delta=0.01)
        mild = polish_pcm(wav[44:], rate, target_rms=0.14)
        self.assertLess(abs(speech_rms(mild, rate) - 0.14), 0.01)

    def test_denoise_hf_preserves_voice_and_calms_fizz(self):
        rate = 48000
        t = np.arange(rate // 2, dtype="float32") / rate
        voice = np.sin(2 * np.pi * 880 * t) * 4000.0
        fizz = np.sin(2 * np.pi * 18500 * t) * 1500.0
        mixed = voice + fizz
        cleaned = denoise_hf(mixed, rate)
        spec_in = np.abs(np.fft.rfft(mixed))
        spec_out = np.abs(np.fft.rfft(cleaned))
        freqs = np.fft.rfftfreq(len(mixed), 1.0 / rate)
        voice_bin = int(np.argmin(np.abs(freqs - 880.0)))
        fizz_bin = int(np.argmin(np.abs(freqs - 18500.0)))
        # Main vocal harmonic stays virtually unchanged; 18.5 kHz fizz is strongly reduced
        self.assertGreater(spec_out[voice_bin] / spec_in[voice_bin], 0.95)
        self.assertLess(spec_out[fizz_bin] / spec_in[fizz_bin], 0.45)

    def test_invalid_samples(self):
        for values in ([], [0.0], [np.nan], [np.inf]):
            with self.assertRaises(ValueError):
                encode_wave(np.array(values), 48000)


class Dummy:
    info = {"unit_test": True}

    def __init__(self):
        self.calls = []

    def warmup(self):
        pass

    def synthesize(self, text, steps, seed, cancel=None, progress=None):
        self.calls.append((text, steps, seed))
        if progress:
            progress(0, steps)
        wav, peak = encode_wave(np.ones(960) * .2, 48000)
        return [Clip(wav, .02, 48000, seed or 0, 1, {}, peak)]


class TurnTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.desk = Desktop(Dummy)
        await self.desk.boot()
        self.desk.voice.calls.clear()

    async def asyncTearDown(self):
        self.desk.worker.shutdown()

    async def test_unset_steps_use_backend_defaults(self):
        from .engine_types import DEFAULT_STEPS

        for metadata, expected in (({}, DEFAULT_STEPS), ({"cpu_mode": "int8", "default_steps": 12}, 12),
                                   ({"default_steps": 40}, 40)):
            with self.subTest(metadata=metadata):
                class Backend(Dummy):
                    info = metadata
                desk = Desktop(Backend)
                try:
                    await desk.boot()
                    self.assertEqual(desk.default_steps, expected)
                    self.assertEqual(desk.cache_steps, expected)
                    self.assertTrue(all(call[1] == expected for call in desk.voice.calls))
                    turn = desk.begin(Input(text="今日は。"))
                    self.assertEqual(turn.steps, expected)
                    desk.finish(turn)
                    manual = desk.begin(Input(text="今日は。", steps=40))
                    self.assertEqual(manual.steps, 40)
                    desk.finish(manual)
                finally:
                    desk.worker.shutdown(wait=True, cancel_futures=True)

    async def test_release_and_reload(self):
        turn = self.desk.begin(Input(text="今日は。"))
        with self.assertRaises(HTTPException):
            await self.desk.release()
        self.assertEqual(self.desk.phase, "ready")
        self.desk.finish(turn)
        await self.desk.release()
        self.assertEqual(self.desk.phase, "idle")
        self.assertFalse(self.desk.cache)
        self.assertIsNone(self.desk.voice)
        await self.desk.boot()
        self.assertEqual(self.desk.phase, "ready")
        self.assertIn("おはよう！", self.desk.cache)

    async def test_waiting_for_more_text(self):
        turn = self.desk.begin(Input(text="おはよう！今日は", final=False))
        events = self.desk.events(turn)
        first = json.loads(await anext(events))
        self.assertTrue(first["cached"])
        self.assertTrue(base64.b64decode(first["wav_base64"]).startswith(b"RIFF"))
        self.assertEqual(self.desk.voice.calls, [])
        turn.feed("休み", True)
        remainder = [json.loads(x) async for x in events]
        self.assertEqual(remainder[0]["text"], "今日は休み")
        self.assertEqual(remainder[-1], {"type": "done", "count": 2})
        self.assertIsNone(self.desk.active)

    async def test_stale_replacement(self):
        old = self.desk.begin(Input(text="古い台詞。次の台詞。"))
        new = self.desk.begin(Input(text="新しい台詞。"))
        self.assertTrue(old.stop.is_set())
        self.assertFalse(old.pending)
        self.assertEqual([json.loads(x) async for x in self.desk.events(old)],
                         [{"type": "interrupted"}])
        self.assertIs(self.desk.active, new)
        with self.assertRaises(HTTPException):
            self.desk.begin(Input(text=""))
        self.assertIs(self.desk.active, new)

    async def test_cache_bypass(self):
        turn = self.desk.begin(Input(text="おはよう！次。", seed=67, emotion="happy"))
        events = [json.loads(x) async for x in self.desk.events(turn)]
        self.assertFalse(events[0]["cached"])
        self.assertEqual([x["seed"] for x in events[:-1]], [67, 68])
        self.assertTrue(self.desk.voice.calls[0][0].startswith("[cheerful and animated]"))

    async def test_interrupt_without_input(self):
        turn = Turn()
        waiting = asyncio.create_task(anext(turn.pieces()))
        await asyncio.sleep(0)
        turn.cancel()
        with self.assertRaises(Interrupted):
            await asyncio.wait_for(waiting, 1)

    async def test_unclaimed_request_expires(self):
        abandoned = self.desk.begin(Input(text="おかえり！"))
        self.desk._expire(abandoned)
        self.assertIsNone(self.desk.active)
        self.assertTrue(abandoned.stop.is_set())
        live = self.desk.begin(Input(text="次の台詞。"))
        live.attached = True
        self.desk._expire(live)
        self.assertIs(self.desk.active, live)
        self.desk.finish(live)

    async def test_turn_reuses_base_seed_across_segments(self):
        long_text = "今日はいい天気だよ。" + "みんなと一緒に遊ぼう。" * 6
        turn = self.desk.begin(Input(text=long_text))
        events = [json.loads(x) async for x in self.desk.events(turn)]
        audio_events = [e for e in events if e["type"] == "audio"]
        self.assertGreater(len(audio_events), 1)
        seeds = {call[2] for call in self.desk.voice.calls}
        self.assertEqual(len(seeds), 1)
        self.assertIsNotNone(next(iter(seeds)))

    async def test_timeout(self):
        with self.assertRaises(TimeoutError):
            await anext(Turn().pieces(timeout=.01))

    async def test_switch_character_via_wake(self):
        from fastapi.testclient import TestClient
        from pet_voice.server import make_app

        created = []

        def factory(character="fubuki"):
            created.append(character)
            d = Dummy()
            d.info = {**d.info, "character": character}
            return d

        app = make_app(
            lambda: factory("fubuki"),
            factories={"rust": factory, "cpu": factory},
            initial="rust",
        )
        with TestClient(app, base_url="http://127.0.0.1") as client:
            for _ in range(50):
                h = client.get("/health").json()
                if h["status"] == "ready":
                    break
                await asyncio.sleep(0.02)
            self.assertEqual(h["character"], "fubuki")
            res = client.post("/v1/wake?engine=rust&character=mio", json={})
            self.assertEqual(res.status_code, 200)
            body = res.json()
            self.assertEqual(body["character"], "mio")
            for _ in range(50):
                h = client.get("/health").json()
                if h["status"] == "ready":
                    break
                await asyncio.sleep(0.02)
            self.assertEqual(h["character"], "mio")
            self.assertEqual(h["runtime"].get("character"), "mio")
        self.assertIn("mio", created)

    async def test_wake_cpu_factory_signature_and_active_turn(self):
        from fastapi.testclient import TestClient
        from pet_voice.server import make_app

        calls = []

        def create_voice(cpu=False, character="fubuki"):
            calls.append((cpu, character))
            d = Dummy()
            d.info = {**d.info, "character": character, "cpu": cpu}
            return d

        app = make_app(
            lambda: create_voice(False, "fubuki"),
            factories={"rust": create_voice, "cpu": lambda character="fubuki": create_voice(True, character)},
            initial="rust",
        )
        with TestClient(app, base_url="http://127.0.0.1") as client:
            for _ in range(50):
                if client.get("/health").json()["status"] == "ready":
                    break
                await asyncio.sleep(0.02)

            # Active turn blocks direct /v1/release with 409.
            turn = app.state.desk.begin(Input(text="テストだよ。"))
            self.assertEqual(client.post("/v1/release", json={}).status_code, 409)
            self.assertIs(app.state.desk.active, turn)

            # /v1/wake cleanly cancels the active turn and switches character without clobbering cpu.
            res = client.post("/v1/wake?engine=rust&character=mio", json={})
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json()["character"], "mio")
            for _ in range(50):
                h = client.get("/health").json()
                if h["status"] == "ready":
                    break
                await asyncio.sleep(0.02)
            self.assertEqual(h["character"], "mio")
            self.assertEqual(h["runtime"]["cpu"], False)
            self.assertIn((False, "mio"), calls)

            catalog = client.get("/v1/characters")
            self.assertEqual(catalog.status_code, 200)
            ids = {item["id"] for item in catalog.json()["items"]}
            self.assertTrue({"fubuki", "mio"}.issubset(ids))

    def test_canonical_wav_and_compact_roundtrip(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from desktop.compact_weights import convert
        from .compact_model import cleanup_compact_safetensors, expand_compact_safetensors
        from .engine_types import canonical_pcm16_wav

        pcm = b"\x00\x00\x01\x00\xff\xff"
        wav = canonical_pcm16_wav(pcm, 48000)
        self.assertEqual(len(wav), 44 + len(pcm))
        self.assertEqual(wav[44:], pcm)
        with wave.open(io.BytesIO(wav), "rb") as stream:
            self.assertEqual((stream.getframerate(), stream.getnchannels(), stream.getsampwidth()), (48000, 1, 2))
            self.assertEqual(stream.readframes(stream.getnframes()), pcm)

        # Build a tiny safetensors file containing an exact BF16-aligned F32 tensor and an I8 tail tensor.
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            f32 = np.array([1.0, -2.5, 0.25, 3.0], dtype="<f4").tobytes()
            i8 = np.array([1, 2, -3, 4], dtype="<i1").tobytes()
            header = {
                "weight": {"dtype": "F32", "shape": [4], "data_offsets": [0, len(f32)]},
                "table": {"dtype": "I8", "shape": [4], "data_offsets": [len(f32), len(f32) + len(i8)]},
            }
            raw_hdr = json.dumps(header, separators=(",", ":")).encode("utf-8")
            raw_hdr += b" " * (-len(raw_hdr) % 8)
            orig_bytes = len(raw_hdr).to_bytes(8, "little") + raw_hdr + f32 + i8
            orig_path = base / "model.safetensors"
            orig_path.write_bytes(orig_bytes)

            convert(orig_path, base / "compact.safetensors")
            (base / "header.bin").write_bytes(len(raw_hdr).to_bytes(8, "little") + raw_hdr)
            orig_path.unlink()

            self.assertTrue(expand_compact_safetensors(orig_path))
            self.assertEqual(orig_path.read_bytes(), orig_bytes)
            cleanup_compact_safetensors(orig_path, session_exit=False)
            self.assertTrue(orig_path.is_file())
            cleanup_compact_safetensors(orig_path, session_exit=True)
            self.assertFalse(orig_path.exists())
            self.assertTrue((base / "compact.safetensors").is_file())


class AccelerationTests(unittest.IsolatedAsyncioTestCase):
    def test_python_worker_dispatches_character_to_both_backends(self):
        import os
        import sys
        from pathlib import Path
        from unittest.mock import MagicMock, patch
        from . import gpu_fallback, worker

        for cpu in (True, False):
            pipe = MagicMock()
            pipe.recv.return_value = ("close", ())
            factory = MagicMock()
            factory.return_value.info = {}
            with (patch.object(gpu_fallback, "runtime_root", return_value=Path.cwd()),
                  patch.object(gpu_fallback, "gpu_voice_class", return_value=factory),
                  patch.object(gpu_fallback, "enable_fast_cpu"),
                  patch.object(sys, "path", sys.path.copy()), patch.dict(os.environ)):
                worker._serve(pipe, None, cpu, 2, True, False, not cpu, "sora")
                self.assertEqual(factory.call_args.kwargs["character"], "sora")
                self.assertEqual(pipe.send.call_args.args[0][0], "ok")

    def test_registered_character_portable_assets(self):
        from dataclasses import replace
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from desktop.package import stage_character
        from .characters import CHARACTERS, character_catalog
        from .gpu_backup.engine import voice_assets

        self.assertEqual(len({s.voice_latent for s in CHARACTERS.values()}), len(CHARACTERS))
        with TemporaryDirectory() as folder:
            root = Path(folder)
            out = root / "app"
            spec = replace(CHARACTERS["sora"], id="guest", voice_config=root / "config_guest.yaml",
                           voice_model=root / "guest/model.safetensors", voice_reference=root / "ref.wav",
                           voice_latent=root / "speaker.pt")
            (root / "guest/tokenizer").mkdir(parents=True)
            (root / "guest/tokenizer/config.json").write_text("{}")
            header = json.dumps({"test": {"dtype": "F32", "shape": [1], "data_offsets": [0, 4]}}).encode()
            spec.voice_model.write_bytes(len(header).to_bytes(8, "little") + header + bytes(4))
            spec.voice_config.touch()
            spec.voice_reference.touch()
            with self.assertRaises(FileNotFoundError):
                stage_character(spec, out, root)
            spec.voice_latent.write_bytes(b"guest")
            stage_character(spec, out, root)
            self.assertEqual((out / "speaker.pt").read_bytes(), b"guest")
            self.assertTrue((out / "ref.wav").is_file())
            self.assertTrue((out / "guest/header.bin").is_file())
            self.assertTrue((out / "guest/tokenizer/config.json").is_file())
            self.assertFalse((out / "guest/model.safetensors").exists())
            portable = replace(spec, voice_model=out / "guest/model.safetensors", voice_latent=out / "speaker.pt")
            with patch.dict(CHARACTERS, guest=portable):
                self.assertEqual(voice_assets("guest"), (portable, out / "guest/compact.safetensors"))
                with self.assertRaises(ValueError):
                    voice_assets("unregistered")
                def guest_status():
                    return next(row for row in character_catalog() if row["id"] == "guest")
                self.assertTrue(guest_status()["voice_ready"])
                self.assertTrue(guest_status()["cpu_assets_ready"])
                portable.voice_latent.unlink()
                self.assertFalse(guest_status()["cpu_assets_ready"])
                with self.assertRaises(FileNotFoundError):
                    voice_assets("guest")
                (out / "guest/header.bin").unlink()
                self.assertFalse(guest_status()["voice_ready"])

    def test_prefs_store_fallback_merge_and_atomic_write(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from . import prefs_store

        with TemporaryDirectory() as tmp:
            store = Path(tmp) / "prefs.json"
            with patch.object(prefs_store, "STORE_PATH", store), \
                    patch.object(prefs_store, "VALID_ENGINES", ("rust", "cpu")):
                # Missing file falls back to defaults.
                prefs = prefs_store.load_prefs()
                self.assertEqual((prefs.character, prefs.engine), ("fubuki", "rust"))

                # Corrupt JSON falls back safely.
                store.write_text("{bad json", encoding="utf-8")
                prefs = prefs_store.load_prefs()
                self.assertEqual((prefs.character, prefs.engine), ("fubuki", "rust"))

                # Save merges valid fields and ignores invalid ones.
                saved = prefs_store.save_prefs(character="mio", engine="cpu")
                self.assertEqual((saved.character, saved.engine), ("mio", "cpu"))
                loaded = prefs_store.load_prefs()
                self.assertEqual((loaded.character, loaded.engine), ("mio", "cpu"))

                merged = prefs_store.save_prefs(character="unknown", engine=None)
                self.assertEqual((merged.character, merged.engine), ("mio", "cpu"))
                self.assertFalse(list(Path(tmp).glob("*.tmp")))

    def test_disk_voice_cache_hit_validation_invalidation_and_lru(self):
        import os
        import time
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from .voice_cache import DiskVoiceCache, VoiceCacheKey

        wav, peak = encode_wave(np.ones(960) * 0.2, 48000)
        clip = Clip(wav, 0.02, 48000, 3000, 12.5, {"sample": 10.0}, peak)

        with TemporaryDirectory() as tmp:
            cache = DiskVoiceCache(cache_dir=Path(tmp), max_entries=2)
            k1 = VoiceCacheKey("rev1", "fubuki", "a", 100, 40, "neutral", None, "おはよう！")
            k2 = VoiceCacheKey("rev1", "fubuki", "a", 100, 40, "neutral", None, "おかえり！")
            k3 = VoiceCacheKey("rev1", "fubuki", "a", 100, 40, "neutral", None, "ありがとう！")

            cache.put(k1, clip)
            hit = cache.get(k1)
            self.assertIsNotNone(hit)
            self.assertEqual(hit.wav, wav)
            self.assertEqual(hit.ms, 0.0)
            self.assertEqual(hit.seed, 3000)

            # Different model_mtime_ns invalidates cache lookup.
            k1_new = VoiceCacheKey("rev1", "fubuki", "a", 200, 40, "neutral", None, "おはよう！")
            self.assertIsNone(cache.get(k1_new))

            # Corrupt/short WAV header is rejected.
            bad_wav = Path(tmp) / f"{k1.digest()}.wav"
            bad_wav.write_bytes(b"NOPE" + b"\x00" * 50)
            self.assertIsNone(cache.get(k1))

            # Restore k1, insert k2 and k3 with staggered mtimes; k1 oldest -> evicted.
            cache.put(k1, clip)
            now = time.time()
            for idx, key in enumerate((k1,)):
                for ext in (".wav", ".json"):
                    os.utime(Path(tmp) / f"{key.digest()}{ext}", (now - 30, now - 30))
            cache.put(k2, clip)
            for ext in (".wav", ".json"):
                os.utime(Path(tmp) / f"{k2.digest()}{ext}", (now - 20, now - 20))
            cache.put(k3, clip)
            self.assertIsNone(cache.get(k1))
            self.assertIsNotNone(cache.get(k2))
            self.assertIsNotNone(cache.get(k3))

    def test_voice_pool_eviction_and_lru(self):
        from .voice_pool import VoicePool

        pool1 = VoicePool(max_resident=1)
        self.assertEqual(pool1.put_warm(("rust", "fubuki"), "v_f"), [])
        self.assertEqual(pool1.put_warm(("rust", "mio"), "v_m"), ["v_f"])
        self.assertIsNone(pool1.get_warm(("rust", "fubuki")))
        self.assertEqual(pool1.get_warm(("rust", "mio")), "v_m")

        pool2 = VoicePool(max_resident=2)
        self.assertEqual(pool2.put_warm(("rust", "fubuki"), "v_f"), [])
        self.assertEqual(pool2.put_warm(("rust", "mio"), "v_m"), [])
        # Touch fubuki so mio becomes LRU.
        self.assertEqual(pool2.get_warm(("rust", "fubuki")), "v_f")
        self.assertEqual(pool2.put_warm(("cpu", "fubuki"), "v_cf"), ["v_m"])
        self.assertEqual(pool2.get_warm(("rust", "fubuki")), "v_f")
        self.assertIsNone(pool2.get_warm(("rust", "mio")))

    def test_create_engine_instance_dispatches_rust_voice(self):
        from unittest.mock import patch
        from . import worker

        sentinel = object()
        with patch.object(worker, "RustVoice", return_value=sentinel) as rust_cls:
            result = worker.create_engine_instance(cpu=False, gpu_backup=False, character="mio")
            self.assertIs(result, sentinel)
            rust_cls.assert_called_once_with(character="mio")

    async def test_wake_pool_warm_hit_and_max_resident_one_order(self):
        from fastapi.testclient import TestClient
        from .server import make_app

        events = []

        class TrackedDummy(Dummy):
            def __init__(self, char):
                super().__init__()
                self.char = char
                self.info = {"unit_test": True, "character": char}
                events.append(("create", char))

            def close(self):
                events.append(("close", self.char))

        # max_resident=1: old voice MUST close BEFORE new voice is created.
        app1 = make_app(
            lambda: TrackedDummy("fubuki"),
            factories={"rust": TrackedDummy},
            initial="rust",
            max_resident=1,
        )
        with TestClient(app1, base_url="http://127.0.0.1") as client:
            for _ in range(50):
                if client.get("/health").json()["status"] == "ready":
                    break
                await asyncio.sleep(0.02)
            res = client.post("/v1/wake?engine=rust&character=mio", json={})
            self.assertEqual(res.status_code, 200)
            for _ in range(50):
                if client.get("/health").json()["status"] == "ready":
                    break
                await asyncio.sleep(0.02)
        self.assertEqual(
            events,
            [("create", "fubuki"), ("close", "fubuki"), ("create", "mio"), ("close", "mio")],
        )

        # max_resident=2: switching back to fubuki is a warm hit (no second create).
        events.clear()
        app2 = make_app(
            lambda: TrackedDummy("fubuki"),
            factories={"rust": TrackedDummy},
            initial="rust",
            max_resident=2,
        )
        with TestClient(app2, base_url="http://127.0.0.1") as client:
            for _ in range(50):
                if client.get("/health").json()["status"] == "ready":
                    break
                await asyncio.sleep(0.02)
            client.post("/v1/wake?engine=rust&character=mio", json={})
            for _ in range(50):
                if client.get("/health").json()["status"] == "ready":
                    break
                await asyncio.sleep(0.02)
            res_back = client.post("/v1/wake?engine=rust&character=fubuki", json={})
            self.assertEqual(res_back.status_code, 200)
            self.assertEqual(res_back.json()["status"], "ready")
            self.assertEqual(res_back.json()["character"], "fubuki")
        self.assertEqual(events.count(("create", "fubuki")), 1)
        self.assertEqual(events.count(("create", "mio")), 1)
        self.assertEqual(len([e for e in events if e[0] == "close"]), 2)

    def test_graph_warmup_uses_registered_steps(self):
        from unittest.mock import Mock
        from .engine_types import STEPS
        from .gpu_backup.engine import Voice

        voice = Voice.__new__(Voice)
        voice.greeting = "おはよう！"
        voice.info = {}
        voice.accelerator = None
        voice.graphs = Mock(slots={})
        voice.synthesize = Mock()
        for steps in STEPS:
            voice.synthesize.reset_mock()
            voice.warmup(steps)
            self.assertEqual([call.kwargs["steps"] for call in voice.synthesize.call_args_list],
                             [steps, steps])
            self.assertFalse(voice.graphs.warming)

    def test_release_after_warm_switch_rebuilds_selected_voice(self):
        from fastapi.testclient import TestClient
        from .server import make_app
        import time

        class TaggedVoice(Dummy):
            def __init__(self, character):
                super().__init__()
                self.character = character

        for count in (1, 2, 3):
            app = make_app(lambda: TaggedVoice("sora"), initial_character="sora",
                           factories={"rust": TaggedVoice}, max_resident=count)
            with self.subTest(count=count), TestClient(app, base_url="http://127.0.0.1") as client:
                def wake(character):
                    client.post("/v1/wake", params={"character": character}, json={}).raise_for_status()
                    for _ in range(100):
                        if client.get("/health").json()["status"] == "ready":
                            break
                        time.sleep(.01)
                    else:
                        self.fail("voice did not become ready")
                    self.assertEqual(app.state.desk.voice.character, character)
                    return app.state.desk.voice

                first = wake("sora")
                wake("mio")
                client.put("/v1/prefs", json={"voice_steps": 40}).raise_for_status()
                cached = wake("sora")
                if count > 1:
                    self.assertIs(cached, first)
                    self.assertEqual(app.state.desk.cache_steps, 24)
                self.assertEqual(client.get("/health").json()["default_steps"], 40)
                client.post("/v1/turns", json={"text": "こんにちは！"}).raise_for_status()
                self.assertEqual(app.state.desk.active.steps, 40)
                client.delete("/v1/turns/" + app.state.desk.active.id).raise_for_status()
                client.post("/v1/release", json={}).raise_for_status()
                self.assertIsNot(wake("sora"), cached)
                self.assertEqual(app.state.desk.default_steps, 40)

    async def test_prefetch_endpoint(self):
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        from . import server

        app = server.make_app(Dummy, initial="rust")
        with patch.object(server, "prefetch_character_assets", return_value=True) as mock_prefetch:
            with TestClient(app, base_url="http://127.0.0.1") as client:
                ok_res = client.post("/v1/prefetch?character=mio", json={})
                self.assertEqual(ok_res.status_code, 200)
                self.assertEqual(ok_res.json(), {"queued": True, "character": "mio"})
                mock_prefetch.assert_called_once_with("mio")

                bad_res = client.post("/v1/prefetch?character=not_real", json={})
                self.assertEqual(bad_res.status_code, 422)

    def test_soft_cancel_keeps_process_warm_within_grace(self):
        import threading
        import time
        from unittest.mock import patch
        from . import engine

        voice = object.__new__(engine.Voice)
        voice._reference = "ref.wav"
        voice._base = "http://127.0.0.1:1"
        voice._ensure_started = lambda: None
        voice._log_tail = lambda: ""
        voice._close_log = lambda: None

        class AliveProc:
            def poll(self):
                return None

        voice._process = AliveProc()
        wav, _ = encode_wave(np.ones(960) * 0.2, 48000)
        headers = {"X-TTS-Stats": json.dumps({"seed": 42, "total_ms": 150})}
        stop_calls = []
        voice._stop_process = lambda *, force=False: stop_calls.append(force)

        def slow_urlopen(_path, _payload=None, *, timeout=5):
            time.sleep(0.15)
            return wav, headers

        voice._urlopen = slow_urlopen
        cancel = threading.Event()
        timer = threading.Timer(0.03, cancel.set)
        timer.start()
        try:
            with self.assertRaises(Interrupted):
                voice.synthesize("おはよう！", steps=40, cancel=cancel)
        finally:
            timer.cancel()
        self.assertEqual(stop_calls, [])

        # Subsequent call still works without restart because process stayed alive.
        clips = voice.synthesize("おはよう！", steps=40)
        self.assertEqual(len(clips), 1)
        self.assertEqual(clips[0].seed, 42)
        self.assertEqual(stop_calls, [])

    def test_soft_cancel_force_kills_after_grace_timeout(self):
        import threading
        import time
        from unittest.mock import patch
        from . import engine

        voice = object.__new__(engine.Voice)
        voice._reference = "ref.wav"
        voice._base = "http://127.0.0.1:1"
        voice._ensure_started = lambda: None
        voice._log_tail = lambda: ""
        voice._close_log = lambda: None

        class AliveProc:
            def poll(self):
                return None

        voice._process = AliveProc()
        release = threading.Event()
        stop_calls = []

        def fake_stop(*, force=False):
            stop_calls.append(force)
            release.set()

        voice._stop_process = fake_stop

        def stuck_urlopen(_path, _payload=None, *, timeout=5):
            release.wait(2.0)
            raise OSError("closed")

        voice._urlopen = stuck_urlopen
        cancel = threading.Event()
        cancel.set()
        with patch.object(engine, "GRACEFUL_CANCEL_S", 0.1):
            # Trigger cancel right after _post_synthesize_interruptible starts.
            cancel.clear()
            timer = threading.Timer(0.02, cancel.set)
            timer.start()
            try:
                with self.assertRaises(Interrupted):
                    voice.synthesize("おはよう！", steps=40, cancel=cancel)
            finally:
                timer.cancel()
                release.set()
        self.assertEqual(stop_calls, [True])

    def test_cacheable_phrases_include_all_greeting_and_welcome_back_pieces(self):
        from .characters import CHARACTERS

        desk = Desktop(Dummy)
        try:
            for char_id, spec in CHARACTERS.items():
                desk.character = char_id
                cacheable = desk._cacheable_phrases()
                lines = ([spec.greeting_ja] if spec.greeting_ja else []) + list(spec.welcome_back_ja)
                self.assertTrue(lines, f"{char_id} should have greeting/welcome_back lines")
                for line in lines:
                    turn = Turn()
                    turn.feed(line, True)
                    for piece in turn.pending:
                        self.assertIn(piece, cacheable, f"missing piece {piece!r} for {char_id}")
        finally:
            desk.worker.shutdown(wait=True, cancel_futures=True)

    async def test_prewarm_resumes_after_initial_greeting_turn_finishes(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from .characters import CHARACTERS
        from .turns import canonical_tts_pieces
        from .voice_cache import DiskVoiceCache

        with TemporaryDirectory() as tmp:
            disk_cache = DiskVoiceCache(cache_dir=Path(tmp))
            desk = Desktop(Dummy, disk_cache=disk_cache)
            try:
                with (
                    patch.object(Desktop, "PREWARM_IDLE_DELAY_S", 0.01),
                    patch.object(Desktop, "PREWARM_INTER_PIECE_DELAY_S", 0.0),
                ):
                    await desk.boot()
                    first_task = desk._prewarm_task
                    self.assertIsNotNone(first_task)

                    # Simulate frontend tryAutoGreet() interrupting the initial prewarm.
                    turn = desk.begin(Input(text="おはよう！"))
                    self.assertTrue(first_task.cancelled() or first_task.cancelling())
                    desk.finish(turn, result="done")

                    resumed_task = desk._prewarm_task
                    self.assertIsNotNone(resumed_task)
                    self.assertIsNot(resumed_task, first_task)
                    await resumed_task

                spec = CHARACTERS["fubuki"]
                expected_pieces = set()
                for line in [spec.greeting_ja, *spec.welcome_back_ja]:
                    expected_pieces.update(canonical_tts_pieces(line))
                warm_cache = desk._warm_state[("rust", "fubuki")][0]
                for piece in expected_pieces:
                    self.assertIn(piece, desk.cache)
                    self.assertIn(piece, warm_cache)
                    key = desk._cache_key(piece, desk.cache_steps, "neutral", None)
                    self.assertIsNotNone(disk_cache.get(key), f"missing disk cache for {piece!r}")

                self.assertIn(("rust", "fubuki"), desk._prewarmed_done)
                desk._start_prewarm()
                self.assertIsNone(desk._prewarm_task)
            finally:
                desk._cancel_prewarm()
                desk.worker.shutdown(wait=True, cancel_futures=True)

    async def test_same_character_wake_cancels_prewarm_and_sets_event(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        from .server import make_app
        from .voice_cache import DiskVoiceCache

        with TemporaryDirectory() as tmp:
            disk_cache = DiskVoiceCache(cache_dir=Path(tmp))
            with (
                patch.object(Desktop, "PREWARM_IDLE_DELAY_S", 30.0),
                patch.object(Desktop, "PREWARM_INTER_PIECE_DELAY_S", 0.0),
            ):
                app = make_app(Dummy, initial="rust", disk_cache=disk_cache)
                with TestClient(app, base_url="http://127.0.0.1") as client:
                    for _ in range(50):
                        if client.get("/health").json()["status"] == "ready":
                            break
                        await asyncio.sleep(0.02)
                    desk = app.state.desk
                    prewarm_task = desk._prewarm_task
                    prewarm_cancel = desk._prewarm_cancel
                    self.assertIsNotNone(prewarm_task)
                    self.assertIsNotNone(prewarm_cancel)
                    self.assertFalse(prewarm_cancel.is_set())

                    res = client.post("/v1/wake?engine=rust&character=fubuki", json={})
                    self.assertEqual(res.status_code, 200)
                    self.assertEqual(res.json()["character"], "fubuki")
                    self.assertTrue(prewarm_cancel.is_set())
                    self.assertTrue(prewarm_task.cancelled() or prewarm_task.cancelling())
                    self.assertIsNone(desk._prewarm_task)

    def test_saved_cpu_engine_is_ignored_where_it_cannot_run(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        from . import prefs_store, server

        with TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "prefs.json"
            store_path.write_text('{"engine": "cpu", "character": "mio"}', encoding="utf-8")
            with patch.object(prefs_store, "STORE_PATH", store_path), \
                    patch.object(prefs_store, "VALID_ENGINES", ("rust",)), \
                    patch.object(server, "VALID_ENGINES", ("rust",)):
                app = server.make_app(Dummy, factories={"rust": Dummy}, persist_prefs=True)
                with TestClient(app, base_url="http://127.0.0.1") as client:
                    prefs = client.get("/v1/prefs").json()
                    self.assertEqual((prefs["engine"], prefs["character"]), ("rust", "mio"))
                    self.assertEqual(client.get("/health").json()["engines"], ["rust"])
                    self.assertEqual(client.put("/v1/prefs", json={"engine": "cpu"}).json()["engine"], "rust")
                    self.assertEqual(client.post("/v1/wake?engine=cpu", json={}).status_code, 409)

    async def test_prefs_roundtrip_and_restart_restores_all_settings(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        from . import prefs_store
        from .server import make_app

        payload = {
            "character": "mio",
            "engine": "cpu",
            "voice_steps": 40,
            "ui_language": "ja",
            "chat_model": "gemini-3.5-flash-lite",
            "voice_volume": 125,
            "ui_volume": 30,
            "live2d_fps": 120,
            "live2d_aa": False,
            "avatar_zoom": 1.15,
            "outfits": {"mio": "mio/models/00014_002/00014_002.model3.json"},
            "bgm_mode": "shuffle",
            "bgm_volume": 60,
            "bgm_enabled": True,
            "bgm_track": "builtin_house_night",
        }
        with TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "prefs.json"
            with patch.object(prefs_store, "STORE_PATH", store_path), \
                    patch.object(prefs_store, "VALID_ENGINES", ("rust", "cpu")):
                app1 = make_app(Dummy, initial="rust", persist_prefs=True)
                with TestClient(app1, base_url="http://127.0.0.1") as c1:
                    before = c1.get("/v1/prefs").json()
                    with patch.object(Path, "replace", side_effect=PermissionError("denied")):
                        failed = c1.put("/v1/prefs", json=payload)
                    self.assertEqual(failed.status_code, 500)
                    self.assertEqual(c1.get("/v1/prefs").json(), before)
                    self.assertFalse(store_path.exists())
                    put_res = c1.put("/v1/prefs", json=payload)
                    self.assertEqual(put_res.status_code, 200)
                    saved = put_res.json()
                    for k, v in payload.items():
                        self.assertEqual(saved[k], v, f"mismatch on {k}")

                # Simulate full app restart with a fresh FastAPI instance.
                app2 = make_app(Dummy, initial="cpu", initial_character="mio", persist_prefs=True)
                with TestClient(app2, base_url="http://127.0.0.1") as c2:
                    for _ in range(50):
                        if c2.get("/health").json()["status"] == "ready":
                            break
                        await asyncio.sleep(0.02)
                    got = c2.get("/v1/prefs").json()
                    for k, v in payload.items():
                        self.assertEqual(got[k], v, f"restart mismatch on {k}")
                    self.assertEqual(app2.state.desk.default_steps, 40)


class EnginePlatformTests(unittest.TestCase):
    def test_platform_defaults_and_env_overrides(self):
        import os
        from unittest.mock import patch
        from . import engine

        self.assertTrue(hasattr(engine, "BINARY"))
        self.assertTrue(hasattr(engine, "RUST_BUILD"))
        self.assertTrue(hasattr(engine, "DECODER_MATH"))

        with patch.object(os, "name", "nt"), patch.dict(os.environ, {}, clear=True):
            self.assertEqual(engine._binary_path().name, "irodori.exe")
            self.assertEqual(engine._rust_build(), "irodori-0.2.0-both-win64-exe-sha256-69055d83f720")
            self.assertEqual(engine._configured_backend(), "cuda")
            self.assertEqual(engine._configured_decoder_math(), "fp16_acc32")
            self.assertIsNone(engine._configured_device("cuda"))
            self.assertIsNone(engine._configured_device("vulkan"))
            self.assertIsNone(engine._configured_budget_mib())

        with patch.object(os, "name", "posix"), patch.dict(os.environ, {}, clear=True):
            self.assertEqual(engine._binary_path().name, "irodori")
            self.assertEqual(engine._rust_build(), "irodori-0.2.0-vulkan-linux-x86_64-sha256-1182e8871aab")
            self.assertEqual(engine._configured_backend(), "vulkan")
            self.assertEqual(engine._configured_decoder_math(), "auto")
            self.assertIsNone(engine._configured_device("vulkan"))
            self.assertIsNone(engine._configured_device("cuda"))
            self.assertIsNone(engine._configured_device("auto"))
            self.assertIsNone(engine._configured_budget_mib())

        with patch.object(os, "name", "posix"), patch.dict(
            os.environ,
            {
                "IRODORI_BACKEND": "AUTO",
                "IRODORI_DECODER_MATH": "fp32",
                "IRODORI_BUDGET_MIB": "2048",
            },
            clear=True,
        ):
            self.assertEqual(engine._configured_backend(), "auto")
            self.assertEqual(engine._configured_decoder_math(), "fp32")
            self.assertEqual(engine._configured_budget_mib(), "2048")

        for raw, expected in (("0", "0"), ("1", "1"), ("auto", None), ("AUTO", None), ("", None), ("   ", None)):
            with self.subTest(IRODORI_DEVICE=raw):
                with patch.object(os, "name", "posix"), patch.dict(
                    os.environ, {"IRODORI_DEVICE": raw}, clear=True
                ):
                    self.assertEqual(engine._configured_device("vulkan"), expected)

    def test_vulkan_device_choice(self):
        import subprocess
        from pathlib import Path
        from unittest.mock import patch
        from . import engine

        small, igpu, big = "RTX · 4096 MiB", "Iris Xe · 11699 MiB", "RTX · 24576 MiB"
        cases = (
            ([small, igpu], "1"), ([small], "0"), ([big, igpu], "0"),
            ([small, "GPU · 2048 MiB"], "0"), (["llvmpipe · 15000 MiB", small], "1"), ([], None),
        )
        for devices, expected in cases:
            with self.subTest(devices=devices):
                done = subprocess.CompletedProcess([], 0, json.dumps({"vulkan": devices}), "")
                env = {"HOME": "project-local-home"}
                with patch.object(engine.subprocess, "run", return_value=done) as run:
                    self.assertEqual(engine._pick_vulkan_device(Path("irodori"), env=env), expected)
                    self.assertIs(run.call_args.kwargs["env"], env)
        with patch.object(engine.subprocess, "run", side_effect=OSError), self.assertLogs(engine.LOG):
            self.assertIsNone(engine._pick_vulkan_device(Path("irodori"), env={}))

    def test_linux_upstream_and_managed_runtime_paths(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from .runtime_paths import select_runtime_binary

        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()

            def select(**env):
                return select_runtime_binary(env=env, system="linux", root=root)

            bundled = root / "pet_voice/rust_runtime/bin/irodori"
            self.assertEqual(select(), bundled)
            managed = select(KONDREAM_IRODORI_VARIANT="vulkan")
            self.assertEqual(managed.parent.parent, root / ".cache/irodori/runtime")
            managed.parent.mkdir(parents=True)
            managed.touch()
            self.assertEqual(select(), managed)
            bundled.parent.mkdir(parents=True)
            bundled.touch()
            self.assertEqual(select(), bundled)
            self.assertEqual(select(KONDREAM_IRODORI_VARIANT="vulkan"), managed)
            cuda = select(IRODORI_BACKEND="cuda")
            self.assertEqual(cuda.parent.parent, managed.parent.parent)
            self.assertTrue(cuda.parent.name.endswith("-cuda"))
            both = select(IRODORI_BACKEND="auto", KONDREAM_IRODORI_VARIANT="both")
            self.assertTrue(both.parent.name.endswith("-both"))
            self.assertEqual(select(IRODORI_BACKEND="auto"), bundled if bundled.is_file() else both)
            both.parent.mkdir(parents=True, exist_ok=True)
            both.touch()
            self.assertEqual(select(IRODORI_BACKEND="auto"), both)
            self.assertEqual(select(IRODORI_BACKEND="cuda", KONDREAM_IRODORI_BIN=str(bundled)), bundled)

    def _make_stub_voice(self, tmp_path, *, binary_name, backend, decoder_math, device, budget_mib):
        from . import engine

        binary = tmp_path / binary_name
        binary.write_bytes(b"stub")
        voice = object.__new__(engine.Voice)
        voice._binary = binary
        voice._backend = backend
        voice._decoder_math = decoder_math
        voice._device = device
        voice._budget_mib = budget_mib
        voice.cuda = backend == "cuda"
        voice.accelerator = True
        voice._config = tmp_path / "config.yaml"
        voice._process = None
        voice._port = None
        voice._base = None
        voice._log = None
        voice.info = {
            "engine": "Rust RSVK",
            "engine_revision": engine._rust_build(),
            "backend": backend,
            "precision": "bf16",
            "codec_math": decoder_math,
        }
        return voice, binary

    def test_restart_expands_missing_model_before_launch(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from . import engine

        with TemporaryDirectory() as tmp:
            voice = engine.Voice.__new__(engine.Voice)
            voice._process = None
            voice._model = Path(tmp) / "model.safetensors"
            voice._binary = Path(tmp) / "missing-engine"
            with patch.object(engine, "expand_compact_safetensors") as expand:
                with self.assertRaises(FileNotFoundError):
                    voice._ensure_started()
            expand.assert_called_once_with(voice._model)

    def test_ensure_started_windows_and_linux_args_env_and_healthz(self):
        import os
        import sys
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from . import engine

        class FakeProc:
            def __init__(self):
                self.pid = 42424
                self.returncode = None

            def poll(self):
                return self.returncode

            def kill(self):
                self.returncode = -9

            def wait(self, timeout=None):
                return self.returncode

        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # Windows defaults: CLI args, PATH, no LD_LIBRARY_PATH, no preexec_fn.
            captured = {}

            def fake_popen(args, **kwargs):
                captured["args"] = args
                captured["env"] = kwargs["env"]
                captured["kwargs"] = kwargs
                captured["preexec_fn"] = kwargs.get("preexec_fn")
                return FakeProc()

            with (
                patch.object(engine, "ROOT", tmp_path),
                patch.object(engine, "os", wraps=os, name="nt"),
                patch.object(engine, "sys", wraps=sys, platform="win32"),
                patch.dict(os.environ, {"PATH": "C:\\Windows"}, clear=True),
                patch.object(engine, "PORT_PROBE_INITIAL_DELAY_S", 0.0),
                patch.object(engine, "_is_port_listening", return_value=True),
                patch.object(engine, "_assign_to_kill_on_close_job", return_value=True) as mock_job,
                patch.object(engine.Voice, "_free_port", return_value=50123),
                patch.object(engine.subprocess, "Popen", side_effect=fake_popen),
            ):
                voice, binary = self._make_stub_voice(
                    tmp_path,
                    binary_name="irodori.exe",
                    backend="cuda",
                    decoder_math="fp16_acc32",
                    device=None,
                    budget_mib=None,
                )
                voice._urlopen = lambda path, payload=None, timeout=5: (
                    json.dumps({
                        "status": "ok",
                        "backend": "cuda",
                        "device": 0,
                        "setup_ms": 120.5,
                        "sample_rate": 48000,
                        "codec_math": "fp16_acc32",
                    }).encode(),
                    {},
                )
                try:
                    voice._ensure_started()
                finally:
                    voice._close_log()

            self.assertEqual(
                captured["args"],
                [
                    str(binary), "--config", str(voice._config),
                    "--backend", "cuda", "--dtype", "bf16", "--decoder-math", "fp16_acc32",
                    "serve", "--bind", "127.0.0.1:50123",
                ],
            )
            self.assertNotIn("LD_LIBRARY_PATH", captured["env"])
            self.assertEqual(captured["env"]["PATH"], str(binary.parent) + ";C:\\Windows")
            self.assertIsNone(captured["preexec_fn"])
            self.assertNotIn("preexec_fn", captured["kwargs"])
            mock_job.assert_called_once()
            self.assertTrue(voice.cuda)
            self.assertTrue(voice.accelerator)
            self.assertEqual(voice.info["backend"], "cuda")
            self.assertEqual(voice.info["codec_math"], "fp16_acc32")
            self.assertEqual(voice.info["status"], "ready")

            # Linux Vulkan with a chosen device: LD_LIBRARY_PATH prepended, preexec_fn set,
            # codec_math updated from /healthz (exact shape from live serve probe).
            captured.clear()
            with (
                patch.object(engine, "ROOT", tmp_path),
                patch.object(engine, "os", wraps=os, name="posix"),
                patch.object(engine, "sys", wraps=sys, platform="linux"),
                patch.dict(os.environ, {"PATH": "/usr/bin", "LD_LIBRARY_PATH": "/opt/lib"}, clear=True),
                patch.object(engine, "PORT_PROBE_INITIAL_DELAY_S", 0.0),
                patch.object(engine, "_is_port_listening", return_value=True),
                patch.object(engine, "_make_pdeathsig_preexec", return_value=lambda: None),
                patch.object(engine, "_get_libc_prctl", return_value=lambda *a: 0),
                patch.object(engine.Voice, "_free_port", return_value=50124),
                patch.object(engine.subprocess, "Popen", side_effect=fake_popen),
            ):
                voice, binary = self._make_stub_voice(
                    tmp_path,
                    binary_name="irodori",
                    backend="vulkan",
                    decoder_math="auto",
                    device="1",
                    budget_mib=None,
                )
                voice._urlopen = lambda path, payload=None, timeout=5: (
                    json.dumps({
                        "status": "ok",
                        "backend": "vulkan",
                        "device": 1,
                        "dtype": "bf16",
                        "codec": "fp32",
                        "codec_math": "fp32",
                        "setup_ms": 379.17,
                        "sample_rate": 48000,
                    }).encode(),
                    {},
                )
                try:
                    voice._ensure_started()
                finally:
                    voice._close_log()

            self.assertEqual(
                captured["args"],
                [
                    str(binary), "--config", str(voice._config),
                    "--backend", "vulkan", "--dtype", "bf16", "--decoder-math", "auto",
                    "--device", "1", "serve", "--bind", "127.0.0.1:50124",
                ],
            )
            self.assertEqual(captured["env"]["LD_LIBRARY_PATH"], f"{binary.parent}:/opt/lib")
            self.assertIsNotNone(captured["preexec_fn"])
            self.assertFalse(voice.cuda)
            self.assertTrue(voice.accelerator)
            self.assertEqual(voice.info["backend"], "vulkan")
            self.assertEqual(voice.info["codec_math"], "fp32")
            self.assertEqual(voice.info["device"], 1)

            # Linux auto + budget_mib + empty LD_LIBRARY_PATH; accepts cuda from /healthz.
            captured.clear()
            with (
                patch.object(engine, "ROOT", tmp_path),
                patch.object(engine, "os", wraps=os, name="posix"),
                patch.object(engine, "sys", wraps=sys, platform="linux"),
                patch.dict(os.environ, {"PATH": "/usr/bin"}, clear=True),
                patch.object(engine, "PORT_PROBE_INITIAL_DELAY_S", 0.0),
                patch.object(engine, "_is_port_listening", return_value=True),
                patch.object(engine, "_make_pdeathsig_preexec", return_value=lambda: None),
                patch.object(engine, "_get_libc_prctl", return_value=lambda *a: 0),
                patch.object(engine.Voice, "_free_port", return_value=50125),
                patch.object(engine.subprocess, "Popen", side_effect=fake_popen),
            ):
                voice, binary = self._make_stub_voice(
                    tmp_path,
                    binary_name="irodori",
                    backend="auto",
                    decoder_math="auto",
                    device=None,
                    budget_mib="2048",
                )
                voice._urlopen = lambda path, payload=None, timeout=5: (
                    json.dumps({
                        "status": "ok",
                        "backend": "cuda",
                        "device": 0,
                        "setup_ms": 200.0,
                        "sample_rate": 48000,
                        "codec_math": "tf32",
                    }).encode(),
                    {},
                )
                try:
                    voice._ensure_started()
                finally:
                    voice._close_log()

            self.assertEqual(
                captured["args"],
                [
                    str(binary), "--config", str(voice._config),
                    "--backend", "auto", "--dtype", "bf16", "--decoder-math", "auto",
                    "--budget-mib", "2048", "serve", "--bind", "127.0.0.1:50125",
                ],
            )
            self.assertEqual(captured["env"]["LD_LIBRARY_PATH"], str(binary.parent))
            self.assertTrue(voice.cuda)
            self.assertEqual(voice.info["backend"], "cuda")
            self.assertEqual(voice.info["codec_math"], "tf32")

            # Mismatched /healthz backend is rejected and times out cleanly.
            with (
                patch.object(engine, "ROOT", tmp_path),
                patch.object(engine, "os", wraps=os, name="posix"),
                patch.object(engine, "sys", wraps=sys, platform="linux"),
                patch.object(engine, "STARTUP_TIMEOUT", 0.05),
                patch.object(engine, "PORT_PROBE_INITIAL_DELAY_S", 0.0),
                patch.object(engine, "_is_port_listening", return_value=True),
                patch.object(engine, "_make_pdeathsig_preexec", return_value=lambda: None),
                patch.object(engine, "_get_libc_prctl", return_value=lambda *a: 0),
                patch.object(engine.Voice, "_free_port", return_value=50126),
                patch.object(engine.subprocess, "Popen", side_effect=fake_popen),
            ):
                voice, _ = self._make_stub_voice(
                    tmp_path,
                    binary_name="irodori",
                    backend="vulkan",
                    decoder_math="auto",
                    device="1",
                    budget_mib=None,
                )
                voice._urlopen = lambda path, payload=None, timeout=5: (
                    json.dumps({"status": "ok", "backend": "cuda"}).encode(),
                    {},
                )
                with self.assertRaises(TimeoutError):
                    voice._ensure_started()

    def test_trim_cuda_and_vulkan_schemas(self):
        from . import engine

        # CUDA schema unchanged.
        cuda_voice = object.__new__(engine.Voice)
        cuda_voice._backend = "cuda"
        cuda_voice._urlopen = lambda path, timeout=3: (
            json.dumps({
                "cuda": {"pool_reserved": 2048 * 2**20, "pool_used": 1536 * 2**20}
            }).encode(),
            {},
        )
        self.assertEqual(
            cuda_voice.trim(),
            {"rust_cuda_pool_reserved_mib": 2048, "rust_cuda_pool_used_mib": 1536},
        )

        # Vulkan top-level "memory" (exact values from live /stats probe).
        vk_voice = object.__new__(engine.Voice)
        vk_voice._backend = "vulkan"
        vk_stats = {
            "backend": "vulkan",
            "info": {"memory": {"active": 1721632680, "reserved": 2555314004}},
            "memory": {"active": 1721632680, "reserved": 2555314004, "peak": 1857481848},
            "usage_budget": [2612838400, 5437915136],
        }
        vk_voice._urlopen = lambda path, timeout=3: (json.dumps(vk_stats).encode(), {})
        self.assertEqual(
            vk_voice.trim(),
            {"rust_vulkan_pool_reserved_mib": 2437, "rust_vulkan_pool_used_mib": 1642},
        )

        # Vulkan fallback via info.memory only.
        vk_nested = {
            "backend": "vulkan",
            "info": {"memory": {"active": 1024 * 2**20, "reserved": 1536 * 2**20}},
        }
        vk_voice._urlopen = lambda path, timeout=3: (json.dumps(vk_nested).encode(), {})
        self.assertEqual(
            vk_voice.trim(),
            {"rust_vulkan_pool_reserved_mib": 1536, "rust_vulkan_pool_used_mib": 1024},
        )

        # Empty /stats payloads.
        cuda_voice._urlopen = lambda path, timeout=3: (b"{}", {})
        self.assertEqual(
            cuda_voice.trim(),
            {"rust_cuda_pool_reserved_mib": 0, "rust_cuda_pool_used_mib": 0},
        )
        vk_voice._urlopen = lambda path, timeout=3: (b"{}", {})
        self.assertEqual(vk_voice.trim(), {})

        # Transport error returns {}.
        def boom(path, timeout=3):
            raise OSError("down")

        vk_voice._urlopen = boom
        self.assertEqual(vk_voice.trim(), {})

    def test_linux_cuda_tile_arguments(self):
        import os
        import sys
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from . import engine

        class FakeProc:
            pid = 51515
            returncode = None

            def poll(self):
                return self.returncode

        for raw, expected in (("", "1024"), ("4096", "4096"), ("2048", "2048"), ("65537", "1024")):
            with self.subTest(IRODORI_TILE=raw), TemporaryDirectory() as tmp:
                root = Path(tmp)
                captured = {}

                def fake_popen(args, **kwargs):
                    captured["args"] = args
                    captured["kwargs"] = kwargs
                    return FakeProc()

                voice = self._make_stub_voice(
                    root, binary_name="irodori", backend="cuda", decoder_math="auto",
                    device=None, budget_mib=None,
                )[0]
                voice.info["status"] = "unstarted"
                voice._urlopen = lambda *a, **kw: (
                    b'{"status":"ok","backend":"cuda","dtype":"bf16","codec_math":"tf32","sample_rate":48000}',
                    {},
                )
                env = {"IRODORI_TILE": raw} if raw else {}
                with (
                    patch.object(engine, "ROOT", root),
                    patch.object(engine, "os", wraps=os, name="posix"),
                    patch.object(engine, "sys", wraps=sys, platform="linux"),
                    patch.dict(os.environ, env, clear=True),
                    patch.object(engine.signal, "SIGKILL", 9, create=True),
                    patch.object(engine, "_get_libc_prctl", return_value=lambda *a: 0),
                    patch.object(engine, "_is_port_listening", return_value=True),
                    patch.object(engine.time, "sleep"),
                    patch.object(engine.subprocess, "Popen", side_effect=fake_popen),
                ):
                    try:
                        voice._ensure_started()
                    finally:
                        voice._close_log()
                args = captured["args"]
                tile_index = args.index("--tile")
                self.assertEqual(args[tile_index:tile_index + 2], ["--tile", expected])
                self.assertGreater(tile_index, args.index("--decoder-math"))
                self.assertLess(tile_index, args.index("serve"))
                self.assertEqual(voice.info["tile_requested"], expected)

    def test_tile_validation_and_linux_only_default(self):
        import os
        from unittest.mock import patch
        from . import engine

        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(engine._configured_tile(system="linux"), "1024")
            self.assertIsNone(engine._configured_tile(system="win32"))
        for raw, expected in (("0", "0"), (" 2048 ", "2048"), ("65536", "65536")):
            with patch.dict(os.environ, {"IRODORI_TILE": raw}, clear=True):
                self.assertEqual(engine._configured_tile(system="linux"), expected)
                self.assertEqual(engine._configured_tile(system="win32"), expected)
        for raw in ("-1", "65537", "abc", "1.5", "１", "9" * 5000):
            with patch.dict(os.environ, {"IRODORI_TILE": raw}, clear=True):
                with self.assertLogs(engine.LOG, level="WARNING"):
                    self.assertEqual(engine._configured_tile(system="linux"), "1024")
                    self.assertIsNone(engine._configured_tile(system="win32"))

    def test_linux_spawn_uses_one_persistent_thread_and_windows_adds_no_preexec(self):
        import threading
        from unittest.mock import patch
        from . import engine

        calls = []
        callers = []

        def fake_popen(args, **kwargs):
            calls.append((threading.get_native_id(), kwargs))
            return object()

        def caller():
            callers.append(threading.get_native_id())
            engine._popen_engine_process(["stub"], system="linux", stdout=-1)

        with (
            patch.object(engine.subprocess, "Popen", side_effect=fake_popen) as popen,
            patch.object(engine, "_get_libc_prctl", return_value=lambda *a: 0) as get_prctl,
            patch.object(engine.signal, "SIGKILL", 9, create=True),
        ):
            threads = [threading.Thread(target=caller, daemon=True) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
                self.assertFalse(thread.is_alive())
            get_prctl.reset_mock()
            engine._popen_engine_process(["stub"], system="win32", stdout=-1)
            get_prctl.assert_not_called()
            error = OSError("mock spawn failure")
            popen.side_effect = error
            with self.assertRaises(OSError) as caught:
                engine._popen_engine_process(["stub"], system="linux")
            self.assertIs(caught.exception, error)
            self.assertTrue(engine._SPAWN_THREAD.is_alive())

        self.assertEqual(len(calls), 3)
        spawn_tid = calls[0][0]
        self.assertEqual(calls[1][0], spawn_tid)
        self.assertNotIn(spawn_tid, callers)
        self.assertTrue(callable(calls[0][1]["preexec_fn"]))
        self.assertTrue(callable(calls[1][1]["preexec_fn"]))
        self.assertEqual(calls[2][1], {"stdout": -1})

    def test_pdeathsig_preexec_sets_signal_and_checks_parent_and_spawn_thread(self):
        from unittest.mock import Mock, patch
        from . import engine

        cases = ((0, 4242, True, False), (-1, 4242, True, True), (0, 1, True, True), (0, 4242, False, True))
        for result, ppid, task_exists, should_exit in cases:
            with self.subTest(result=result, ppid=ppid, task_exists=task_exists):
                prctl = Mock(return_value=result)
                with (
                    patch.object(engine.signal, "SIGKILL", 9, create=True),
                    patch.object(engine.os, "getppid", return_value=ppid),
                    patch.object(engine.os.path, "exists", return_value=task_exists) as exists,
                    patch.object(engine.os, "_exit") as exit_mock,
                ):
                    preexec = engine._make_pdeathsig_preexec(
                        prctl=prctl, parent_pid=4242, parent_tid=4243
                    )
                    preexec()
                prctl.assert_called_once_with(1, 9, 0, 0, 0)
                if result == 0 and ppid == 4242:
                    exists.assert_called_once_with("/proc/4242/task/4243")
                if should_exit:
                    exit_mock.assert_called_once_with(1)
                else:
                    exit_mock.assert_not_called()


@unittest.skipUnless(__import__("sys").platform.startswith("linux"), "Linux process semantics only")
class LinuxEngineProcessTests(unittest.TestCase):
    def _helper(self, source):
        from contextlib import contextmanager
        import ctypes
        import os
        import signal
        import subprocess
        import sys
        import time
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from textwrap import dedent
        from . import engine

        @contextmanager
        def run():
            libc_prctl = engine._get_libc_prctl()
            previous = ctypes.c_int()

            def prctl(option, arg):
                if libc_prctl(option, arg, 0, 0, 0) != 0:
                    raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))

            prctl(37, ctypes.addressof(previous))  # PR_GET_CHILD_SUBREAPER
            prctl(36, 1)  # PR_SET_CHILD_SUBREAPER: reap an orphan even under a slow PID 1.
            root = Path(__file__).resolve().parents[1]
            temp_root = root / ".cache" / "tmp"
            temp_root.mkdir(parents=True, exist_ok=True)
            temp = TemporaryDirectory(prefix="pdeathsig-", dir=temp_root)
            helper = None
            try:
                helper = subprocess.Popen(
                    [sys.executable, "-B", "-E", "-s", "-c", dedent(source)],
                    cwd=str(root),
                    env={
                        "PATH": os.defpath, "HOME": temp.name, "TMPDIR": temp.name,
                        "TMP": temp.name, "TEMP": temp.name,
                        "XDG_CACHE_HOME": temp.name, "XDG_CONFIG_HOME": temp.name,
                        "XDG_DATA_HOME": temp.name,
                    },
                    start_new_session=True,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                yield helper
            finally:
                if helper is not None:
                    try:
                        os.killpg(helper.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    if helper.poll() is None:
                        helper.wait(timeout=5)
                    deadline = time.monotonic() + 5
                    while True:
                        try:
                            pid, _ = os.waitpid(-helper.pid, os.WNOHANG)
                        except ChildProcessError:
                            break
                        if not pid:
                            if time.monotonic() >= deadline:
                                raise AssertionError("test process group did not exit")
                            time.sleep(0.02)
                    if helper.stdout:
                        helper.stdout.close()
                    if helper.stderr:
                        helper.stderr.close()
                temp.cleanup()
                prctl(36, previous.value)

        return run()

    def test_child_survives_exit_of_short_lived_caller_thread(self):
        with self._helper("""
            import subprocess, sys, threading, time
            from pet_voice.engine import _popen_engine_process
            children = []
            def spawn_from_request_thread():
                children.append(_popen_engine_process(
                    [sys.executable, "-B", "-c", "import time; time.sleep(20)"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                ))
            thread = threading.Thread(target=spawn_from_request_thread)
            thread.start()
            thread.join(timeout=10)
            if thread.is_alive() or len(children) != 1:
                raise RuntimeError("short-lived caller thread did not finish spawning")
            child = children[0]
            try:
                time.sleep(0.5)
                if child.poll() is not None:
                    raise RuntimeError("child died when its caller thread exited")
            finally:
                child.kill()
                child.wait(timeout=5)
        """) as helper:
            self.assertEqual(helper.wait(timeout=15), 0)

    def test_child_is_killed_and_reaped_after_parent_sigkill(self):
        import os
        import select
        import signal
        import time

        with self._helper("""
            import subprocess, sys
            from pet_voice.engine import _popen_engine_process
            child = _popen_engine_process(
                [sys.executable, "-B", "-c", "import time; time.sleep(20)"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            print(child.pid, flush=True)
            child.wait(timeout=30)
        """) as helper:
            ready, _, _ = select.select([helper.stdout], [], [], 10)
            self.assertTrue(ready, "outer helper did not report child PID in time")
            data = os.read(helper.stdout.fileno(), 128).strip()
            self.assertTrue(data.isdigit(), f"unexpected helper output: {data!r}")
            child_pid = int(data)
            helper.kill()
            self.assertEqual(helper.wait(timeout=5), -signal.SIGKILL)
            deadline = time.monotonic() + 3
            while True:
                pid, status = os.waitpid(child_pid, os.WNOHANG)
                if pid:
                    self.assertEqual(os.waitstatus_to_exitcode(status), -signal.SIGKILL)
                    break
                self.assertLess(time.monotonic(), deadline, f"child {child_pid} survived parent SIGKILL")
                time.sleep(0.02)


if __name__ == "__main__":
    unittest.main()
