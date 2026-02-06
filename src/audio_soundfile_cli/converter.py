from __future__ import annotations

import logging
import subprocess
import tempfile
import wave
from shutil import which
from array import array
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

from sf2utils.sf2parse import Sf2File

LOGGER = logging.getLogger(__name__)

DEFAULT_NOTE = 60  # C4 in MIDI
DEFAULT_NOTE_NAME = "C4"
DEFAULT_NOTE_LENGTH_S = 2.0
INSTRUMENT_FALLBACK_S = 5.0
INSTRUMENT_RELEASE_TAIL_S = 1.0
DEFAULT_SAMPLE_RATE = 44100
TRIM_SILENCE_THRESHOLD = 64


@dataclass
class ConvertOptions:
    recursive: bool
    fluidsynth: str
    note: Optional[int] = None


class ConversionError(RuntimeError):
    pass


def collect_sf2_files(input_path: Path, recursive: bool) -> list[Path]:
    if input_path.is_file():
        if input_path.suffix.lower() != ".sf2":
            raise ConversionError(f"Input file is not .sf2: {input_path}")
        return [input_path]

    if not input_path.exists():
        raise ConversionError(f"Input path does not exist: {input_path}")

    pattern = "**/*.sf2" if recursive else "*.sf2"
    return sorted(p for p in input_path.glob(pattern) if p.is_file())


def ensure_output_dir(sf2_path: Path) -> Path:
    output_dir = sf2_path.with_suffix("")
    output_dir.mkdir(parents=True, exist_ok=True)
    return output_dir


def sanitize_filename(value: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in value.strip())
    return cleaned or "unnamed"


def _midi_note_name(note: int) -> str:
    names = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
    octave = (note // 12) - 1
    return f"{names[note % 12]}{octave}"


def _data_to_list(data) -> list[int]:
    if hasattr(data, "tolist"):
        return data.tolist()
    try:
        return list(data)
    except TypeError:
        return [int(data)]


def _data_to_bytes(data) -> bytes:
    if isinstance(data, (bytes, bytearray, memoryview)):
        return bytes(data)
    if hasattr(data, "tobytes"):
        return data.tobytes()
    pcm = array("h", _data_to_list(data))
    return pcm.tobytes()


def _apply_loop(
    data,
    loop_start: Optional[int],
    loop_end: Optional[int],
    label: Optional[str] = None,
    sample_width: int = 2,
) -> tuple[object, Optional[tuple[int, int]]]:
    if isinstance(data, (bytes, bytearray, memoryview)):
        base = bytes(data)
        if loop_start is None or loop_end is None:
            return base, None

        length_frames = len(base) // sample_width
        if loop_start < 2:
            LOGGER.warning("Ignoring loop for %s: start too early (%s)", label or "sample", loop_start)
            return base, None
        if loop_end <= loop_start:
            LOGGER.warning("Ignoring loop for %s: end <= start (%s <= %s)", label or "sample", loop_end, loop_start)
            return base, None
        if loop_end > length_frames:
            LOGGER.warning(
                "Ignoring loop for %s: end past data length (%s > %s)",
                label or "sample",
                loop_end,
                length_frames,
            )
            return base, None

        start = loop_start * sample_width
        end = loop_end * sample_width
        loop_segment = base[start:end]
        if not loop_segment:
            return base, None

        repeated = base + loop_segment * 5
        return repeated, (loop_start, loop_end)

    base = _data_to_list(data)
    if loop_start is None or loop_end is None:
        return base, None

    length = len(base)
    if loop_start < 2:
        LOGGER.warning("Ignoring loop for %s: start too early (%s)", label or "sample", loop_start)
        return base, None
    if loop_end <= loop_start:
        LOGGER.warning("Ignoring loop for %s: end <= start (%s <= %s)", label or "sample", loop_end, loop_start)
        return base, None
    if loop_end > length:
        LOGGER.warning("Ignoring loop for %s: end past data length (%s > %s)", label or "sample", loop_end, length)
        return base, None

    loop_segment = base[loop_start:loop_end]
    if not loop_segment:
        return base, None

    repeated = base + loop_segment * 5
    return repeated, (loop_start, loop_end)


def write_wav(path: Path, sample_rate: int, data, sample_width: int = 2) -> None:
    pcm_bytes = _data_to_bytes(data)
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(sample_width)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(pcm_bytes)


def _trim_wav_trailing_silence(path: Path, threshold: int = 0) -> None:
    try:
        with wave.open(str(path), "rb") as wav_in:
            params = wav_in.getparams()
            channels = params.nchannels
            sample_width = params.sampwidth
            frame_count = params.nframes
            if frame_count == 0:
                return
            pcm_bytes = wav_in.readframes(frame_count)
    except wave.Error as exc:
        LOGGER.warning("Failed reading wav for trimming: %s (%s)", path, exc)
        return

    if sample_width == 1:
        samples = array("b")
    elif sample_width == 2:
        samples = array("h")
    elif sample_width == 4:
        samples = array("i")
    else:
        LOGGER.warning("Unsupported sample width for trimming: %s (%s)", path, sample_width)
        return

    samples.frombytes(pcm_bytes)
    total_samples = len(samples)
    if channels <= 0:
        return
    total_frames = total_samples // channels
    if total_frames == 0:
        return

    last_frame = -1
    for frame_index in range(total_frames - 1, -1, -1):
        offset = frame_index * channels
        if any(abs(samples[offset + ch]) > threshold for ch in range(channels)):
            last_frame = frame_index
            break

    if last_frame == -1 or last_frame == total_frames - 1:
        return

    trimmed_samples = samples[: (last_frame + 1) * channels]
    with wave.open(str(path), "wb") as wav_out:
        wav_out.setparams(params)
        wav_out.writeframes(trimmed_samples.tobytes())


def _note_in_range(note: int, key_range: Optional[Iterable[int]]) -> bool:
    if key_range is None:
        return True
    return int(key_range[0]) <= note <= int(key_range[1])


def _instrument_note(instrument) -> int:
    return DEFAULT_NOTE


def _instrument_timing(instrument) -> tuple[float, Optional[float], bool]:
    max_sample_s = 0.0
    max_loop_s = None
    has_loop = False

    for inst_bag in getattr(instrument, "bags", []):
        if inst_bag.sample is None:
            continue

        sample = inst_bag.sample
        sample_rate = getattr(sample, "sample_rate", DEFAULT_SAMPLE_RATE)
        duration_frames = getattr(sample, "duration", 0)
        if duration_frames:
            max_sample_s = max(max_sample_s, duration_frames / float(sample_rate))

        if inst_bag.sample_loop or inst_bag.sample_loop_on_noteoff:
            loop_start = inst_bag.cooked_loop_start
            loop_end = inst_bag.cooked_loop_end
            if loop_end > loop_start > 0:
                has_loop = True
                loop_s = (loop_end - loop_start) / float(sample_rate)
                if loop_s > 0:
                    max_loop_s = loop_s if max_loop_s is None else max(max_loop_s, loop_s)

    return max_sample_s, max_loop_s, has_loop


def _preset_timing(preset, note: int) -> tuple[float, Optional[float], bool]:
    max_sample_s = 0.0
    max_loop_s = None
    has_loop = False

    for bag in preset.key_bags(note):
        instrument = bag.instrument
        if instrument is None:
            continue
        for inst_bag in getattr(instrument, "bags", []):
            if inst_bag.sample is None:
                continue
            if not _note_in_range(note, inst_bag.key_range):
                continue

            sample = inst_bag.sample
            sample_rate = getattr(sample, "sample_rate", DEFAULT_SAMPLE_RATE)
            duration_frames = getattr(sample, "duration", 0)
            if duration_frames:
                max_sample_s = max(max_sample_s, duration_frames / float(sample_rate))

            if inst_bag.sample_loop or inst_bag.sample_loop_on_noteoff:
                loop_start = inst_bag.cooked_loop_start
                loop_end = inst_bag.cooked_loop_end
                if loop_end > loop_start > 0:
                    has_loop = True
                    loop_s = (loop_end - loop_start) / float(sample_rate)
                    if loop_s > 0:
                        max_loop_s = loop_s if max_loop_s is None else max(max_loop_s, loop_s)

    return max_sample_s, max_loop_s, has_loop


def extract_samples(sf2_path: Path, output_dir: Path, note: Optional[int]) -> None:
    with sf2_path.open("rb") as handle:
        sf2 = Sf2File(handle)

        if note is not None and 0 <= note <= 127:
            note_label = _midi_note_name(note)
        else:
            note_label = DEFAULT_NOTE_NAME
        for sample in sf2.samples:
            if getattr(sample, "name", None) == "EOS":
                continue
            name = sanitize_filename(f"{sf2_path.stem}_sample_{sample.name}_{note_label}")
            sample_rate = getattr(sample, "sample_rate", DEFAULT_SAMPLE_RATE)
            loop_start = getattr(sample, "start_loop", None)
            loop_end = getattr(sample, "end_loop", None)
            sample_width = getattr(sample, "sample_width", 2)
            sample_data = getattr(sample, "sample_data", None)
            if sample_data is None:
                sample_data = getattr(sample, "data", None)
            if sample_data is None:
                try:
                    sample_data = sample.raw_sample_data
                except Exception as exc:
                    LOGGER.warning("Sample data missing for %s in %s (%s)", sample.name, sf2_path, exc)
                    continue
            if sample_data is None:
                LOGGER.warning("Sample data missing for %s in %s", sample.name, sf2_path)
                continue

            data = sample_data
            wav_path = output_dir / f"{name}.wav"
            write_wav(wav_path, sample_rate, data, sample_width=sample_width)


def _validate_sf2(sf2_path: Path) -> None:
    with sf2_path.open("rb") as handle:
        sf2 = Sf2File(handle)

    samples = [s for s in sf2.samples if getattr(s, "name", None) != "EOS"]
    presets = [p for p in sf2.presets if getattr(p, "name", None) != "EOP"]
    instruments = [i for i in sf2.instruments if getattr(i, "name", None) != "EOI"]

    if not samples and not presets and not instruments:
        raise ConversionError(
            f"{sf2_path} contains only EOS/EOP/EOI terminators; no usable samples, presets, or instruments."
        )

    if not samples:
        raise ConversionError(f"{sf2_path} contains no usable samples (only EOS).")
    if not presets:
        raise ConversionError(f"{sf2_path} contains no usable presets (only EOP).")
    if not instruments:
        raise ConversionError(f"{sf2_path} contains no usable instruments (only EOI).")


def _write_variable_length(value: int) -> bytes:
    buffer = value & 0x7F
    while value >> 7:
        value >>= 7
        buffer <<= 8
        buffer |= ((value & 0x7F) | 0x80)
    result = bytearray()
    while True:
        result.append(buffer & 0xFF)
        if buffer & 0x80:
            buffer >>= 8
        else:
            break
    return bytes(result)


def _write_midi(
    path: Path,
    program: int,
    bank: int,
    note: int,
    duration_s: float,
    release_s: float = 0.0,
) -> None:
    ppq = 480
    tempo_bpm = 120
    ticks_per_second = ppq * (tempo_bpm / 60.0)
    duration_ticks = int(duration_s * ticks_per_second)
    release_ticks = int(release_s * ticks_per_second)

    channel = 9 if bank == 128 else 0
    status_cc = 0xB0 | (channel & 0x0F)
    status_pc = 0xC0 | (channel & 0x0F)
    status_on = 0x90 | (channel & 0x0F)
    status_off = 0x80 | (channel & 0x0F)

    events = bytearray()
    events += b"\x00" + bytes([status_cc, 0x00, (bank >> 7) & 0x7F])
    events += b"\x00" + bytes([status_cc, 0x20, bank & 0x7F])
    events += b"\x00" + bytes([status_pc, program & 0x7F])
    # Small delay to ensure program change is applied before note-on.
    events += b"\x01" + bytes([status_on, note & 0x7F, 100])
    events += _write_variable_length(duration_ticks) + bytes([status_off, note & 0x7F, 0])
    events += _write_variable_length(release_ticks) + b"\xFF\x2F\x00"

    track = bytearray()
    track += b"MTrk"
    track += len(events).to_bytes(4, byteorder="big")
    track += events

    header = bytearray()
    header += b"MThd"
    header += (6).to_bytes(4, byteorder="big")
    header += (1).to_bytes(2, byteorder="big")
    header += (1).to_bytes(2, byteorder="big")
    header += ppq.to_bytes(2, byteorder="big")

    with path.open("wb") as handle:
        handle.write(header)
        handle.write(track)


def _preset_note(preset, note_override: Optional[int]) -> tuple[int, str]:
    if isinstance(note_override, int) and 0 <= note_override <= 127:
        return note_override, _midi_note_name(note_override)
    return DEFAULT_NOTE, DEFAULT_NOTE_NAME


def render_instruments(sf2_path: Path, output_dir: Path, fluidsynth: str, note_override: Optional[int]) -> None:
    with sf2_path.open("rb") as handle:
        sf2 = Sf2File(handle)

    resolved = which(fluidsynth) if fluidsynth else None
    if not resolved:
        raise ConversionError(
            "Fluidsynth executable not found. "
            "Install fluidsynth or pass --fluidsynth with the full path."
        )

    sf2_stem = sanitize_filename(sf2_path.stem)
    rendered: set[str] = set()
    rendered_presets: set[str] = set()
    preset_name_counts: dict[str, int] = {}
    instrument_name_counts: dict[str, int] = {}

    for preset in sf2.presets:
        preset_name_raw = getattr(preset, "name", "")
        if preset_name_raw == "EOP":
            continue
        program = getattr(preset, "preset", 0)
        bank = getattr(preset, "bank", 0)
        preset_name = sanitize_filename(preset_name_raw)
        preset_name_counts[preset_name] = preset_name_counts.get(preset_name, 0) + 1
        preset_suffix = ""
        if preset_name_counts[preset_name] > 1:
            preset_suffix = f"_{preset_name_counts[preset_name]}"
        preset_base_name = f"{sf2_stem}_preset_{preset_name}{preset_suffix}"
        if preset_base_name not in rendered_presets:
            rendered_presets.add(preset_base_name)
            note, note_label = _preset_note(preset, note_override)
            max_sample_s, max_loop_s, has_loop = _preset_timing(preset, note)

            def _render_preset(wav_path: Path, note_length: float) -> None:
                with tempfile.TemporaryDirectory() as tmp_dir:
                    midi_path = Path(tmp_dir) / "render.mid"
                    _write_midi(
                        midi_path,
                        program,
                        bank,
                        note,
                        note_length,
                        release_s=0.0,
                    )

                    cmd = [
                        resolved,
                        "-ni",
                        "-T",
                        "wav",
                        "-o",
                        f"synth.sample-rate={DEFAULT_SAMPLE_RATE}",
                        "-F",
                        str(wav_path),
                        str(sf2_path),
                        str(midi_path),
                    ]
                    LOGGER.info(
                        "Rendering preset %s (bank %s program %s) -> %s",
                        preset.name,
                        bank,
                        program,
                        wav_path,
                    )
                    try:
                        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
                    except subprocess.TimeoutExpired as exc:
                        raise ConversionError(
                            f"Fluidsynth timed out after 30s for {sf2_path} preset {preset.name}"
                        ) from exc
                    if result.stdout:
                        LOGGER.debug("Fluidsynth stdout (%s): %s", preset.name, result.stdout.strip())
                    if result.stderr:
                        LOGGER.debug("Fluidsynth stderr (%s): %s", preset.name, result.stderr.strip())
                    if result.returncode != 0:
                        raise ConversionError(
                            "Fluidsynth failed for "
                            f"{sf2_path} preset {preset.name}: {result.stderr.strip()}"
                        )
                    if not wav_path.exists():
                        raise ConversionError(
                            f"Fluidsynth completed but did not produce output file: {wav_path}"
                        )
                    if wav_path.stat().st_size == 0:
                        raise ConversionError(
                            f"Fluidsynth produced an empty output file: {wav_path}"
                        )
                _trim_wav_trailing_silence(wav_path, threshold=TRIM_SILENCE_THRESHOLD)

            base_note_length = max_sample_s
            if base_note_length <= 0:
                base_note_length = INSTRUMENT_FALLBACK_S

            if has_loop:
                loop_note_length = base_note_length
                if max_loop_s is not None and max_loop_s > 0:
                    loop_note_length = max(loop_note_length, max_loop_s)
                wav_path = output_dir / f"{preset_base_name}_loop_{note_label}.wav"
                _render_preset(wav_path, loop_note_length)
            else:
                wav_path = output_dir / f"{preset_base_name}_{note_label}.wav"
                _render_preset(wav_path, base_note_length)

        for bag in getattr(preset, "bags", []):
            instrument = getattr(bag, "instrument", None)
            if instrument is None:
                continue

            instrument_name = sanitize_filename(getattr(instrument, "name", ""))
            instrument_name_counts[instrument_name] = instrument_name_counts.get(instrument_name, 0) + 1
            instrument_suffix = ""
            if instrument_name_counts[instrument_name] > 1:
                instrument_suffix = f"_{instrument_name_counts[instrument_name]}"
            base_name = f"{sf2_stem}_instrument_{instrument_name}{instrument_suffix}"
            if base_name in rendered:
                continue
            rendered.add(base_name)

            note = _instrument_note(instrument)
            if isinstance(note_override, int) and 0 <= note_override <= 127:
                note = note_override
            note_label = _midi_note_name(note)
            max_sample_s, max_loop_s, has_loop = _instrument_timing(instrument)

            def _render_instrument(wav_path: Path, note_length: float) -> None:
                with tempfile.TemporaryDirectory() as tmp_dir:
                    midi_path = Path(tmp_dir) / "render.mid"
                    _write_midi(
                        midi_path,
                        program,
                        bank,
                        note,
                        note_length,
                        release_s=0.0,
                    )

                    cmd = [
                        resolved,
                        "-ni",
                        "-T",
                        "wav",
                        "-o",
                        f"synth.sample-rate={DEFAULT_SAMPLE_RATE}",
                        "-F",
                        str(wav_path),
                        str(sf2_path),
                        str(midi_path),
                    ]
                    LOGGER.info(
                        "Rendering instrument %s (bank %s program %s) -> %s",
                        instrument.name,
                        bank,
                        program,
                        wav_path,
                    )
                    try:
                        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
                    except subprocess.TimeoutExpired as exc:
                        raise ConversionError(
                            f"Fluidsynth timed out after 30s for {sf2_path} instrument {instrument.name}"
                        ) from exc
                    if result.stdout:
                        LOGGER.debug("Fluidsynth stdout (%s): %s", instrument.name, result.stdout.strip())
                    if result.stderr:
                        LOGGER.debug("Fluidsynth stderr (%s): %s", instrument.name, result.stderr.strip())
                    if result.returncode != 0:
                        raise ConversionError(
                            "Fluidsynth failed for "
                            f"{sf2_path} instrument {instrument.name}: {result.stderr.strip()}"
                        )
                    if not wav_path.exists():
                        raise ConversionError(
                            f"Fluidsynth completed but did not produce output file: {wav_path}"
                        )
                    if wav_path.stat().st_size == 0:
                        raise ConversionError(
                            f"Fluidsynth produced an empty output file: {wav_path}"
                        )
                _trim_wav_trailing_silence(wav_path, threshold=TRIM_SILENCE_THRESHOLD)

            base_note_length = max_sample_s
            if base_note_length <= 0:
                base_note_length = INSTRUMENT_FALLBACK_S

            if has_loop:
                loop_note_length = base_note_length
                if max_loop_s is not None and max_loop_s > 0:
                    loop_note_length = max(loop_note_length, max_loop_s)
                wav_path = output_dir / f"{base_name}_loop_{note_label}.wav"
                _render_instrument(wav_path, loop_note_length)
            else:
                wav_path = output_dir / f"{base_name}_{note_label}.wav"
                _render_instrument(wav_path, base_note_length)

        # Per-instrument metadata is written in the single SF2 report.


def convert_sf2_file(sf2_path: Path, options: ConvertOptions) -> None:
    output_dir = ensure_output_dir(sf2_path)
    LOGGER.info("Converting %s -> %s", sf2_path, output_dir)
    _validate_sf2(sf2_path)
    extract_samples(sf2_path, output_dir, options.note)
    render_instruments(sf2_path, output_dir, options.fluidsynth, options.note)
    write_sf2_report(sf2_path)


def convert_path(input_value: str, options: ConvertOptions) -> None:
    input_path = Path(input_value)
    if not input_path.exists():
        fallback = Path.cwd() / input_value
        if fallback.exists():
            input_path = fallback

    sf2_files = collect_sf2_files(input_path, options.recursive)
    if not sf2_files:
        raise ConversionError(f"No .sf2 files found at {input_path}")

    for sf2_file in sf2_files:
        convert_sf2_file(sf2_file, options)


def write_sf2_report(sf2_path: Path) -> None:
    report_path = sf2_path.parent / f"{sf2_path.stem}.txt"
    with sf2_path.open("rb") as handle:
        sf2 = Sf2File(handle)

        lines: list[str] = []
        info = sf2.info
        lines.append(f"soundfont: {sf2_path.name}")
        lines.append(f"bank_name: {getattr(info, 'bank_name', '')}")
        lines.append(f"sound_engine: {getattr(info, 'sound_engine', '')}")
        lines.append(f"version: {getattr(info, 'version', '')}")
        if getattr(info, "rom_name", None):
            lines.append(f"rom_name: {info.rom_name}")
        if getattr(info, "rom_version", None):
            lines.append(f"rom_version: {info.rom_version}")
        if getattr(info, "creation_date", None):
            lines.append(f"creation_date: {info.creation_date}")
        if getattr(info, "designers", None):
            lines.append(f"designers: {info.designers}")
        if getattr(info, "intended_product", None):
            lines.append(f"intended_product: {info.intended_product}")
        if getattr(info, "copyright", None):
            lines.append(f"copyright: {info.copyright}")
        if getattr(info, "comments", None):
            lines.append(f"comments: {info.comments}")
        if getattr(info, "tool", None):
            lines.append(f"tool: {info.tool}")

        lines.append("")
        lines.append("samples:")
        for sample in sf2.samples:
            name = getattr(sample, "name", "")
            if name == "EOS":
                continue
            lines.append(f"- name: {name}")
            lines.append(f"  sample_rate: {getattr(sample, 'sample_rate', '')}")
            lines.append(f"  start: {getattr(sample, 'start', '')}")
            lines.append(f"  end: {getattr(sample, 'end', '')}")
            lines.append(f"  start_loop: {getattr(sample, 'start_loop', '')}")
            lines.append(f"  end_loop: {getattr(sample, 'end_loop', '')}")
            lines.append(f"  sample_type: {getattr(sample, 'sample_type', '')}")
            lines.append(f"  original_pitch: {getattr(sample, 'original_pitch', '')}")
            lines.append(f"  pitch_correction: {getattr(sample, 'pitch_correction', '')}")

        lines.append("")
        lines.append("presets:")
        for preset in sf2.presets:
            name = getattr(preset, "name", "")
            if name == "EOP":
                continue
            lines.append(f"- name: {name}")
            lines.append(f"  bank: {getattr(preset, 'bank', '')}")
            lines.append(f"  program: {getattr(preset, 'preset', '')}")
            try:
                key_range = preset.key_range
                if key_range:
                    lines.append(f"  key_range: {key_range[0]}-{key_range[-1]}")
            except Exception:
                pass

            for bag in getattr(preset, "bags", []):
                instrument = getattr(bag, "instrument", None)
                if instrument is None:
                    continue
                lines.append(f"  instrument: {getattr(instrument, 'name', '')}")
                for inst_bag in getattr(instrument, "bags", []):
                    sample = getattr(inst_bag, "sample", None)
                    if sample is None:
                        continue
                    lines.append(f"    sample: {getattr(sample, 'name', '')}")
                    if inst_bag.key_range is not None:
                        lines.append(f"    key_range: {inst_bag.key_range[0]}-{inst_bag.key_range[1]}")
                    if inst_bag.velocity_range is not None:
                        lines.append(f"    velocity_range: {inst_bag.velocity_range[0]}-{inst_bag.velocity_range[1]}")
                    if inst_bag.sample_loop or inst_bag.sample_loop_on_noteoff:
                        lines.append(
                            f"    loop: {inst_bag.cooked_loop_start}-{inst_bag.cooked_loop_end}"
                        )
                    if inst_bag.tuning is not None:
                        lines.append(f"    tuning: {inst_bag.tuning}")
                    if inst_bag.fine_tuning is not None:
                        lines.append(f"    fine_tuning: {inst_bag.fine_tuning}")
                    if inst_bag.pan is not None:
                        lines.append(f"    pan: {inst_bag.pan}")

    report_path.write_text("\n".join(lines) + "\n", encoding="utf8")
