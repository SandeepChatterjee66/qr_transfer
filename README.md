# QR Transfer

Transfer files between two computers without any network connection. The only channels are physical ones: screen, camera, sound, or copy-paste.

There are four independent tools. Pick whichever channel is available.

| Module | Channel | Speed | Best for |
|--------|---------|-------|----------|
| **text** | Copy-paste via cloud docs | Instant | Any size, when you have cloud doc access |
| **video** | QR codes on screen → phone camera | up to ~16 KB/s at 50 fps | Medium files, phone as bridge |
| **audio** | Sound through air (speaker → mic) | ~3.8 KB/s (OFDM), ~100 B/s (MFSK) | No line-of-sight needed |
| **flash** | Color grid on screen → webcam | ~1-3.4 KB/s | Direct screen-to-webcam |

## Quick Start

### Text (simplest — works immediately)
```bash
cd text/
pip install zstandard pyyaml

# Encode (auto-copies to clipboard if small):
python text_transfer.py E ./myfile.pdf

# On target computer, paste text into file, then:
python text_transfer.py D ./pasted.txt
```

### Video (QR codes)
```bash
cd video/
pip install qrcode opencv-python pyzbar numpy Pillow
brew install zbar  # macOS (or: apt install libzbar0)

# Sender (displays QR fullscreen):
python qr_transfer.py S ./myfile.pdf --fullscreen

# Receiver (reads via webcam, can start first and waits for sender):
python qr_transfer.py R --live
```

### Audio (sound through air)
```bash
cd audio/
pip install numpy zstandard sounddevice

# Receiver (start first, waits for sender's chirp):
python audio_transfer.py R --live

# Sender (plays audio through speakers):
python audio_transfer.py S ./myfile.txt --play
```

### Flash (color grid)
```bash
cd flash/
pip install opencv-python numpy zstandard

# Sender (displays color grid fullscreen):
python flash_transfer.py S ./myfile.txt --play

# Receiver (reads via webcam):
python flash_transfer.py R --live
```

## Install Everything
```bash
pip install numpy zstandard pyyaml opencv-python qrcode pyzbar Pillow \
            reedsolo sounddevice cryptography flask
brew install zbar  # macOS
```

## Project Structure
```
qr_transfer/
├── text/       Copy-paste transfer via cloud documents
├── video/      QR code video transfer
├── audio/      Sound-based transfer (OFDM fast + MFSK reliable)
├── flash/      Screen color grid + webcam
└── README.md   This file
```

## How to Choose

- Large files → `text` (no size limit, just more chunks)
- A phone at hand → `video` (record screen with phone, decode on target)
- Computers side by side → `flash` or `video --live` (direct screen→webcam)
- No camera line-of-sight → `audio` (works around corners, through walls)
- Highest reliability → `text` (digital copy-paste has zero channel noise)

## Security

The text and video modules support optional AES-256-GCM encryption (`--password` or `-p`). The audio and flash modules have no encryption.
Web UIs bind to localhost only (127.0.0.1).
