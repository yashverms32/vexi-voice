# Vexi Voice

Say "Hey Vexi" to a laptop, or open a web app on an iPhone, and have a spoken conversation with an assistant that can check servers, read notes and pass on messages. Listening for the wake phrase, speech recognition and the voice all run on your own machines. Only text goes to Claude.

![The iPhone app: ready, answering a question, and asking before it sends a message](docs/phone-app.png)

This is a personal project, published so others can read it, borrow from it or run it. It works with [vexi-server](https://github.com/yashverms32/vexi-server), which gives Claude the tools.

## What it does

- **Wakes on its own phrase.** A small model trained for "Hey Vexi" listens on the laptop. A second check with Whisper filters out weak matches.
- **Holds a conversation.** It listens for a follow-up after each answer, and you can interrupt it while it speaks.
- **Knows when it isn't being spoken to.** Overheard speech after a false start gets no answer.
- **Asks before it acts.** Saving, changing or sending anything needs a clear spoken yes, checked by code and not by the model.
- **Keeps costs small.** The service has daily and monthly spending limits. The voice is free because it runs locally.

Measured in real use: 1.3 to 2.8 seconds from the end of a recording to the first sound over eight laptop questions, and 10 of 10 set questions right on the iPhone. Failures and fixes are written down too, in [TESTING.md](TESTING.md).

## How it fits together

```mermaid
flowchart LR
  L["Laptop app<br/>wake phrase, Whisper, Kokoro"] -->|"text + device token"| V["Voice service"]
  I["iPhone web app"] -->|"audio, behind Cloudflare Access"| P["Phone service<br/>Whisper, Kokoro"]
  P -->|"text + device token"| V
  V -->|"text"| C["Claude API"]
  V -->|"tools (MCP)"| S["vexi-server"]
```

| Folder | What it is | Built with |
| --- | --- | --- |
| [`service/`](service) | Takes a question as text, asks Claude, runs tools, and enforces approvals and spending limits | TypeScript, Node 24 |
| [`laptop/`](laptop) | Windows tray app: wake phrase, microphone, speech and shortcuts | Python 3.14 |
| [`phone/`](phone) | Home Screen web app, and the server that listens and speaks for it | Python 3.13, plain JavaScript |

## Security design

- **Approvals are enforced in code.** When Claude wants to save or send, the service holds the exact action and reads it back. Only a whole-phrase yes from the same device within two minutes releases it, once.
- **Each device has its own token.** The service stores only a hash, so one device can be cut off alone. A `status` device can only check servers.
- **The Claude key never leaves the service.** The page that faces the internet runs in a separate container.
- **Two checks on the phone's sign-in.** Cloudflare Access checks who you are, then the phone service verifies Cloudflare's signature itself. It refuses to start if that isn't configured.
- **Locked-down containers.** Read-only disk, no extra privileges, and memory and process limits. No port is open to the network.
- **Little is kept.** Conversations stay in memory for 15 minutes. Logs hold tool names, times and cost, never what was said.

Phone audio does pass through Cloudflare, which decrypts traffic on the way to your server.

Found a security problem? See [SECURITY.md](SECURITY.md).

## Set it up

You need a Claude API key, a running [vexi-server](https://github.com/yashverms32/vexi-server), and Docker on the machine that hosts the service.

### 1. Voice service

```bash
cd service
cp .env.example .env
npm ci
npm run new-device -- laptop full
```

`new-device` prints a token for the device and a matching line for `DEVICES` in `.env`. Fill in the rest of `.env`, then:

```bash
docker compose up -d --build
```

The container joins the Docker network `vexi-app`, which vexi-server creates. It listens only on the host itself, so put a private connection such as Tailscale in front of it to reach it from the laptop.

Try it without a microphone. Set `VOICE_URL` and `VOICE_TOKEN` in `.env`, then run `npm run ask -- "How is my server doing?"`.

**Use your own names.** Speech recognition often mishears unusual names. Put your servers, projects and their usual mishearings in `OWNER_CONTEXT`, and the names themselves in `HINT_WORDS` on each device.

### 2. Laptop app (Windows 11)

```powershell
cd laptop
py -3.14 -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
copy .env.example .env
```

Models aren't included, and the app never downloads them by itself:

| Put here | Files |
| --- | --- |
| `laptop/models/` | [kokoro-v1.0.onnx](https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx) and [voices-v1.0.bin](https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin) |
| `laptop/models/whisper/` | The faster-whisper `base.en` model, in the Hugging Face cache layout |
| `laptop/models/wake/` | A wake phrase model. For openWakeWord models, also `melspectrogram.onnx` and `embedding_model.onnx` |

The default phrase is "Hey Jarvis", using openWakeWord's ready-made model, which is licensed for **non-commercial use only**. To use your own phrase, train one with [LiveKit WakeWord](https://github.com/livekit/livekit-wakeword) and set `WAKE_MODEL` and `WAKE_PHRASE`.

```powershell
.\.venv\Scripts\python -m vexi --check
.\.venv\Scripts\python -m vexi
```

Say the wake phrase and your question, or press Ctrl+Alt+V. Ctrl+Alt+M mutes, which really closes the microphone.

<details>
<summary>All laptop settings and commands</summary>

| Setting | Default | Purpose |
| --- | --- | --- |
| VOICE_URL, VOICE_TOKEN | required | Service address and device token |
| HOTKEY, MUTE_HOTKEY | Ctrl+Alt+V, Ctrl+Alt+M | Talk and mute shortcuts |
| WAKE | 1 | Wake listening and follow-ups. 0 means shortcut only |
| WAKE_MODEL | models/wake/hey_jarvis_v0.1.onnx | Wake model path, relative to `laptop/` |
| WAKE_PHRASE | hey jarvis | The phrase, for the second check and for removing it from the question |
| WAKE_THRESHOLD | 0.5 | Score needed to wake |
| WAKE_COOLDOWN | 2 | Seconds between wakes |
| FOLLOW_UP_SECONDS | 6 | How long to wait for a follow-up. 0 turns it off |
| INTERRUPT | wake | `wake`, `speech` or `off` while thinking and speaking. Use `speech` only with headphones |
| WHISPER_MODEL, HINT_WORDS | base.en, empty | Speech recognition model, and names it should expect |
| VOICE, SPEED | af_heart, 1.0 | Kokoro voice and speed |
| INPUT_DEVICE, OUTPUT_DEVICE | system defaults | Audio device numbers or names |
| SHOW_TEXT | 1 | Show what was heard and answered in the console |

`--devices` lists audio devices, `--voices` plays samples, `--say "Hello"` speaks a line, and `--wake-test` counts false starts for an evening without contacting any service.

</details>

### 3. iPhone app

To try the page on your own computer, copy `phone/.env.example` to `.env`, fill in the voice service's address and a second device token, and point the model paths at the laptop's models. Then run `python -m app` from `phone/` and open http://localhost:3200.

To use it on an iPhone:

1. In Cloudflare Zero Trust, make an Access application for the address you want, allowing only your email. Do this **before** the address exists.
2. Create a device token, then set `AUTH=access`, `HOST=0.0.0.0`, `ALLOWED_HOSTS` and the three `ACCESS_` settings in `phone/.env`. Add `voice` to `ALLOWED_HOSTS` in `service/.env`.
3. Run `docker compose up -d --build` in `phone/`. The image downloads its models and checks them against fixed hashes.
4. Route your Cloudflare tunnel to `http://phone:3200` over the Docker network `vexi-phone`, then add the DNS record.
5. Open the address in Safari, sign in, and choose Share, then Add to Home Screen.

A web app can't listen while it's closed. Apple's Vocal Shortcuts can open it when you say a phrase.

<details>
<summary>All phone settings</summary>

| Setting | Default | Purpose |
| --- | --- | --- |
| AUTH | access | `access` verifies Cloudflare's sign-in. `local` works only on the same computer |
| HOST, PORT | 127.0.0.1, 3200 | Listening address and port |
| ALLOWED_HOSTS | required for Access | Permitted host names, separated by commas |
| ACCESS_TEAM, ACCESS_AUD, ACCESS_EMAIL | required for Access | Cloudflare team name, application audience tag and your email |
| VOICE_URL, VOICE_TOKEN | required | Voice service address and device token |
| HINT_WORDS | empty | Names speech recognition should expect |
| VOICE, SPEED | af_heart, 1.0 | Kokoro voice and speed |
| THREADS | 4 | Processor threads for speech |
| MODELS_DIR, WHISPER_DIR | /models, MODELS_DIR/whisper | Where the models are |

`docker compose run --rm --build trial` measures how fast a machine hears and speaks before you commit to hosting it there.

</details>

## Tests

```bash
cd service && npm test
cd phone && python -m pytest -m "not models"
cd laptop && python -m pytest -m "not models"
```

They need no microphone, speaker, API key or network service. Leave out `-m "not models"` to also test the real speech models, once you have them. The laptop tests need Windows.

## Decisions worth knowing

| Decision | Why |
| --- | --- |
| Local speech instead of a live voice API | Free, and laptop audio never leaves the laptop. The cost is some extra delay |
| Claude Haiku for answers | Fast and cheap enough for short spoken replies. One setting changes it |
| Hold every write until a spoken yes | Anyone nearby can say a wake phrase, and speech gets misheard |
| Whisper on the server for the phone | Safari's speech recognition isn't dependable in Home Screen apps |
| Plain HTML, CSS and JavaScript for the page | No build step or packages on the part that faces the internet |

## Licence

[MIT](LICENSE). The Geist fonts in `phone/web/` have their own [open licence](phone/web/geist-license.txt). Models and libraries you download have their own terms, and some speech libraries are GPL.
