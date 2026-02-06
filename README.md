# audio-soundfile-cli

CLI script for converting SoundFont `.sf2` files to WAV outputs.

The project will take either a path, or a filename as input.\
If path, it will look into that directory and convert .sf2-files to .wav-files.\
If option `-r` or `--recursive` is utilized, it will traverse all directories in the path and convert .sf2-files to .wav-files.

For each .sf2-file:
- A directory is to be created in he same directory as the .sf2-file, where the directory shall have the same name, except extension .sf2.
- A .txt file with the same name as the instrument, that contains information about the instrument configuration.

The conversion to wav will be performed according to the following:
- All embedded PCM samples in the .sf2 is to be convert to wav, with the naming of the sample-name in the .sf2-file, and added with `_sample_`.
- All presets and instruments in the .sf2 is to be converted through SF2 → SFZ (+ WAVs) using FluidSynth.
  - Naming of wav-file includes `_instrument_` or `_preset_`.
  - Default render in key/pitch C4, if not otherwise stated as option.
    - Key is added to the filename.
  - For instruments with loop-points set, the filename is added with `_loop_`.

All output is appended to a txt-file with the same name as the CLI-script.

## Versions:
0.0.1 - First version with wibe-conding and Codex.

## Install (dev)

### Python
Install Python 3.11

### Dev
- Install VS Code
- Install Git for Windows: https://gitforwindows.org/
- Install GitHub CLI: https://cli.github.com/

### Extensions
Add the following extensions in VS Code:
- Python + Pylance (Microsoft)
- ESLint (for Node/TS)
- Prettier (formatting)
- GitHub Pull Requests and Issues

### FluidSynth
`fluidsynth` (https://www.fluidsynth.org/) installed and available on PATH (for instrument rendering).\
On windows, install with a Package Manager such as Chocolatey with `choco install fluidsynth`.

### Setup Git
Inside project-folder:
```
git config --global user.name "MYUSERNAMEINGIT"
git config --global user.email "MYEMAILINGIT"
git init
git add .
git commit -m "Initial commit"
gh auth login
gh repo create audio-soundfile-cli --source=. --private --push
```

### Setup PowerShell
Run the following PowerShell-command: `Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy Unrestricted`

### Setup the environment
In PowerShell run:
```
python -m venv .venv
.\.venv\Scripts\activate
```

### Build
In PowerShell run:
```
pip install -e .
```

## Usage

Usage: audio-soundfile-cli [OPTIONS] COMMAND [ARGS]

Arguments:
```
wav_path      FILE or PATH [required]        
```

Options:
```
--note                          Override MIDI note number (0-127) for instrument/preset renders. Defaults to C4.
--recursive     -r              Recursive walk through PATH for .sf2-files.
--fluidsynth            [PATH]  Path to FluidSynth library or executable (only required if not already in PATH).
--verbose       -v              Verbose output.
--help          -h              Show help message and exit.
```

Commands:
``` 
version         Show version.
convert         Convert SoundFile (.sf2) to wav-files [default].
```

## Example to convert a single SoundFont:
```
audio-soundfile-cli convert path\to\soundfont.sf2
```

## Example to set note D4 instead of default C4:
```
audio-soundfile-cli convert path\to\soundfont.sf2 --note 62
```

## Example to convert all `.sf2` files in a directory:
```
audio-soundfile-cli convert path\to\folder
```

## Example to convert all `.sf2` files in a directory and all recursive directories:
```
audio-soundfile-cli convert path\to\folder --recursive
```

## Example to use a specific fluidsynth binary:
```
audio-soundfile-cli convert path\to\soundfont.sf2 --fluidsynth C:\\path\\to\\fluidsynth.exe
```