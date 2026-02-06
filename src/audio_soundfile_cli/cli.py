import logging
from pathlib import Path

import typer

from audio_soundfile_cli import __version__
from audio_soundfile_cli.converter import ConversionError, ConvertOptions, convert_path

app = typer.Typer(add_completion=False, help="Audio soundfile CLI utilities.")
LOG_FILE_NAME = "audio-soundfile-cli.txt"


def configure_logging(verbose: bool) -> None:
    log_level = logging.DEBUG if verbose else logging.INFO
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")

    console_handler = logging.StreamHandler()
    console_handler.setLevel(log_level)
    console_handler.setFormatter(logging.Formatter("%(message)s"))

    log_path = (Path.cwd() / LOG_FILE_NAME).resolve()
    file_handler = logging.FileHandler(log_path, mode="a", encoding="utf8")
    file_handler.setLevel(log_level)
    file_handler.setFormatter(formatter)

    root = logging.getLogger()
    root.setLevel(log_level)
    root.handlers = [console_handler, file_handler]
    logging.info("Logging to %s", log_path)
    typer.echo(f"Logging to {log_path}")


@app.command("version")
def version() -> None:
    """Show the CLI version."""
    typer.echo(__version__)


@app.command("convert")
def convert(
    input_path: str = typer.Argument(..., help="Path or filename to a .sf2 or directory."),
    recursive: bool = typer.Option(False, "--recursive", "-r", help="Traverse directories recursively."),
    fluidsynth: str = typer.Option("fluidsynth", help="Path to the fluidsynth executable."),
    note: int = typer.Option(
        None,
        "--note",
        min=0,
        max=127,
        help="Override MIDI note number (0-127) for instrument/preset renders and naming.",
    ),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Enable debug logging."),
) -> None:
    """Convert .sf2 files to WAV outputs."""
    configure_logging(verbose)
    try:
        convert_path(input_path, ConvertOptions(recursive=recursive, fluidsynth=fluidsynth, note=note))
    except ConversionError as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc


if __name__ == "__main__":
    app()
