# The Ken stick

A small device you talk to Ken through: hold its button, talk, let go, and Ken answers out loud.
It is an [M5Stack StickS3](https://docs.m5stack.com/en/core/StickS3) (ESP32-S3, microphone, speaker, 135 x 240 screen) running the program in this folder.

## Setting one up

Plug the stick into a Mac that runs Ken. The app asks whether to set it up. One click, then:

1. A new stick needs one thing done by hand: hold the small power button (low on the left side) until its green light blinks. The stick switches itself off when a computer tries to do this for it, so it can't be skipped. A stick that already runs Ken's program skips this step.
2. Ken puts the program on the stick (about half a minute).
3. You give it your Wi-Fi name and password. They go to the stick; Ken doesn't keep them.
4. Ken pairs the stick with this computer and waits until the stick has reached it over Wi-Fi.

Unplug it and hold the big button to talk. What you say lands in the Home chat like any other message.

The stick works on the same Wi-Fi as the computer, while Ken is running there. It uses 2.4 GHz Wi-Fi.

## What is here

- `program/`: the built program, as Ken puts it on the stick. `firmware.bin` is the program itself (version 0.4); `bootloader.bin`, `partitions.bin` and `boot_app0.bin` are the standard start-up parts it needs.
- `src/`: its source (`main.cpp`, and `face.h` for the face on the screen). `platformio.ini` builds it.

## How it talks to Ken

- Over USB, during set-up: plain command lines (`status`, `wifi`, `key`, `host`, `ip`, `port`; see `command()` in `src/main.cpp`). The Mac side is `stick_setup.py`.
- Over Wi-Fi, afterwards: HTTP to a port Ken opens only once a stick is set up (`stick.py`). Requests are taken from the local network only and need the key the stick was given over USB.
  - `GET /ping`: is Ken there, and which program does it have for the stick. A stick running a different one fetches it from `GET /fw` when left alone, and goes back to the one before if the new one can't reach Ken.
  - `POST /talk`: one recording (16 kHz, 16-bit, one channel). Ken writes down the words and answers in the Home chat.
  - `GET /poll`, `GET /audio`: the answer, as text for the screen and speech for the speaker, sentence by sentence.
  - `POST /battery`: the battery level, every few minutes.

## Building the program

```
pip install platformio
cd device && pio run
cp .pio/build/m5stack-sticks3/{bootloader,partitions,firmware}.bin program/
```

`boot_app0.bin` comes with the Arduino framework for this chip (`tools/partitions/boot_app0.bin`) and never changes.
A stick that is already set up takes a new `program/firmware.bin` over Wi-Fi by itself, from the Ken it is paired with.

## Trying set-up without a stick

`tests/stick_sim.py` is a stand-in stick: it answers on a TCP port the way the real one answers on USB, and reaches Ken's port for the stick over HTTP the way the real one does over Wi-Fi.

```
python tests/stick_sim.py --mode new --hold-after 6 --port 5599
KEN_STICK_USB=socket://127.0.0.1:5599 KEN_STICK_WRITER="python tests/stick_sim.py --write" ./dev.sh
```

`KEN_STICK_USB=off` stops Ken from looking for a stick at all. `KEN_STICK_PORT` changes the port (7779), `KEN_STICK_VOICE` the voice (any name from `say -v ?`).
