# Voice: Siri, HomePod, Nest and XiaoAI with UniHome AI

This page says what works today, step by step, and what does not. Everything here is off until
you turn on **AI control** (AI page in the UniHome panel). Nothing below changes your default
Assist pipeline, and UniHome never calls an AI service you did not set up.

| You say it to | What happens | Works |
| --- | --- | --- |
| Siri on iPhone, Mac, Watch (shortcut "Assist prompt") | text goes to the UniHome AI pipeline, the device reads the answer | yes |
| Siri on a HomePod ("personal request" runs the shortcut on your iPhone) | UniHome AI runs, **UniHome speaks the answer on the HomePod** | yes, with the second recipe below |
| Siri on a HomePod, simple commands ("turn on the lamp") | Siri uses Apple Home (HomeKit Bridge or Matter), no AI needed | yes, already works |
| Google / Nest speaker | Google's assistant (Gemini for Home) answers. Nest cannot be routed to Assist or UniHome AI | no |
| Nest speaker as an output | UniHome AI answers and steward alerts are spoken on it | yes |
| XiaoAI speaker as an output | UniHome AI answers and alerts are spoken with the speaker's own `play-text` | yes |
| XiaoAI speaker as an input ("管家, ...") | lane R12 xiaoai1, opt-in, **not part of this page** | not yet |

## 1. Spoken answers and alerts (AI page, card "Spoken answers")

What is spoken:

* the answer to a command typed in the panel or sent by the `unihome.ai_command` service;
* AI steward alerts: only a run that did something or needs your confirm. "Nothing to do" and
  errors are never spoken; the same alert is not repeated within an hour.
* **Not** spoken: answers inside Assist (the voice pipeline reads those itself) and previews.

Steps:

1. AI page: turn on **AI control** first.
2. Card **Spoken answers**: pick the speakers and put them in fallback order (arrows).
   * `media_player` entities: HomePod through `apple_tv` or Music Assistant, Nest and other
     cast devices. The list shows which integration each player comes from.
   * XiaoAI speakers known to UniHome (any device whose spec has the intelligent-speaker service).
3. Choose the **TTS engine** (or leave "First available"). Media players are routed in three
   tiers:
   * **Music Assistant AirPlay 2** (`via == "music_assistant"`): calls
     `music_assistant.play_announcement` with a cached TTS media source (`cache=True`) — fast and
     reliable for HomePods.
   * **Pre-warmed cached local-file `apple_tv` HomePod**: splits long replies into ~25–40 char
     sentence chunks, pre-warms the TTS audio file locally, and plays each chunk via
     `media_player.play_media` with top-level `announce: true`.
   * **Standard `tts.speak` (`cache=True`)** for Cast / Sonos / DLNA / ESPHome, falling back to
     `media_player.play_media` with a TTS media source.
4. Press **Test** on one speaker, or **Test voice** for the whole list. The test works while
   spoken answers are still off, reports telemetry (`method`, `tts_ms`, `play_ms`), and shows the
   error code (plus an AirPlay access hint when needed) next to a speaker that failed.
5. Turn on **Speak AI answers and alerts**. Optional: quiet hours (alerts only; answers you
   asked for are still spoken), and "speak on every speaker" instead of "stop at the first that works".

If a speaker fails, the code says why:

| Code | Meaning |
| --- | --- |
| `not_found`, `unavailable` | the entity or device is gone or offline |
| `no_tts` | no TTS engine: pick one in the card |
| `tts_failed` | `tts.speak` and `play_media` both failed on this player |
| `timeout` | no answer in 25 s |
| `no_text_action`, `device_refused` | a XiaoAI model without `play-text` and `execute-text-directive`, or the speaker refused |

Alert skips (not errors): `quiet_hours`, `repeat`, `rate_limit` (at most 6 spoken lines a minute).

### HomePod: apple_tv or Music Assistant

Both can be in the list. A HomePod mini that shows up twice (once as `apple_tv`, once as a Music
Assistant player) can be added twice: put the **Music Assistant** player first (`recommended` in
the picker). Test each.

Known trouble, from Home Assistant forums and issues, not from this project: TTS to a HomePod
through the `apple_tv` integration times out after about 10 s on some setups and breaks after some
iOS or HomePod updates ([workaround thread](https://community.home-assistant.io/t/working-solution-homepod-gen-1-tts-via-pyatv-fix-for-the-10-second-timeout-ha-green-piper-june-2026/1015165),
[issue 157471](https://github.com/home-assistant/core/issues/157471)); several HomePods at once
can cut the message off. UniHome mitigates `apple_tv` timeouts by pre-warming cached local-file TTS
in ~25–40 character chunks and returning an AirPlay access hint when Home Settings block local
speakers (`Speakers & TV Access -> Anyone on Same Network`, no password), while Music Assistant
remains the preferred AirPlay 2 path. Nest minis can
also fail while Nest Hubs work ([thread](https://community.home-assistant.io/t/tts-speak-working-with-google-hub-but-not-mini/994465)).
Use `tts.macos_say` when you want the text to stay on this Mac; `edge_tts` and
`google_translate` send the answer text to the internet.

## 2. One-click voice pipeline

AI page, card **Voice pipeline for Siri and Assist**, button **Create UniHome AI voice pipeline**.
It creates the Assist pipeline "UniHome AI":

* conversation agent: UniHome AI (it exists once AI control is on); language Chinese;
* **prefer local intents: on**. Home Assistant tries its own intents for entities exposed to Assist
  first, and only sends the rest to UniHome AI. Simple commands stay fast and offline;
* speech-to-text and text-to-speech: copied from your existing pipelines. A Chinese pipeline
  (for example "OPENAI") is the source if there is one, otherwise your preferred pipeline.
  If the copied engine is not Chinese the card shows a warning with the code (`stt_language_not_zh`,
  `tts_language_not_zh`, `no_stt`, `no_tts`); fix it in Settings, Voice assistants;
* your default pipeline stays as it is. Press the button again and the same pipeline is updated
  (agent, local intents, a missing engine); your voice and language changes are kept.

Then in Settings, Voice assistants you can make it the preferred one, or leave it and pick it per
shortcut or per voice satellite.

## 3. Siri

### Simple commands

Say "Hey Siri, turn on the desk lamp". This is Apple Home talking to the HomeKit Bridge or Matter
hub, and it is the fastest path. Give entities short, unique names and a room; UniHome AI is not
involved.

### Open questions and AI commands: shortcut on iPhone, Mac or Watch

Needs the Home Assistant Companion app (iOS 18 or later for the Assist actions).

1. Create the pipeline (section 2).
2. Shortcuts app, new shortcut, three actions:
   1. **Dictate text**;
   2. **Home Assistant, Assist prompt** with that text, server = yours, pipeline = **UniHome AI**
      ([Companion docs](https://companion.home-assistant.io/docs/integrations/siri-shortcuts/));
   3. **Speak text** with the response.
3. Name it, for example "管家". Say "Hey Siri, 管家", then your request.
   Shortcuts started by Siri use Siri's language ([Home Assistant docs](https://www.home-assistant.io/voice_control/apple/)),
   so set Siri to Chinese for Chinese requests.

### On a HomePod (personal requests)

1. Home app, HomePod settings: turn on **Personal Requests** for that HomePod. The iPhone must be
   on the same Wi-Fi and nearby ([Apple](https://support.apple.com/en-sg/guide/homepod/apde6dc8093d/1.0/homepod/1.0)).
2. Siri can run shortcuts from a HomePod ([Apple](https://support.apple.com/en-me/guide/shortcuts/apd07c25bb38/ios)).
   The shortcut itself runs on your iPhone, so the "Speak text" action would talk from the
   **phone**, not the HomePod (reported by users in
   [this thread](https://community.home-assistant.io/t/talk-to-your-ha-voice-assistant-via-siri/905997)).
3. So let UniHome speak the answer. Make a second shortcut, "管家 HomePod":
   1. **Dictate text**;
   2. **Home Assistant, Perform action**: action `unihome.ai_command`, data
      `{"text": "<the dictated text>", "area": "Living Room", "speaker": "media_player.homepod", "speak": true}`
      (insert the variable, keep the JSON valid).
      Optional `unihome.ai_command` fields:
      * `speaker`: override which speaker plays the answer (`media_player.*` entity ID, XiaoAI DID,
        or friendly name / room match);
      * `area`: room/area context hint (also used to match a speaker when `speaker` is omitted);
      * `speak`: `true` forces spoken output for this call even if global spoken answers are off,
        `false` mutes spoken output for this call;
      * `dry_run` / `language`: preview without executing, or override reply language.
      The user of the Companion app must be an HA admin (unless `allow_non_admin_service` is
      explicitly enabled).
4. In the AI page, add that HomePod (`music_assistant` or `apple_tv` entity) to **Spoken answers**
   and turn it on (or pass `speaker` + `speak: true`). The answer of `ai_command` is spoken on the
   HomePod by UniHome, no matter where the shortcut ran.

### Voice readiness audit & Shortcut recipes

The AI page also provides zero-I/O readiness tools:

* **Voice readiness audit** (`unihome/ai_voice_audit`): inspects non-excluded devices for
  duplicate names in the same room, raw placeholder names, room-prefixed names (`alias_fixes`),
  generic multi-gang switch labels, and the HomeKit 150-accessory bridge budget (`homekit_budget`).
* **One-click alias fixes** (`unihome/ai_voice_fix`): writes short room-stripped voice aliases onto
  Home Assistant entity registry entries so Assist and HomeKit recognize natural names.
* **Shortcut recipe generator** (`unihome/ai_shortcut_recipes`): returns ready-to-copy recipes for
  **iPhone Assist**, **HomePod Personal Request** (`unihome.ai_command` JSON with `area` and
  `speaker`), and a **100% local HomeKit Script YAML** (`script.unihome_voice_command`).

What does not work: the HomePod cannot run Assist by itself, there is no wake word or satellite in
this house, and the "Dictate text" prompt from a HomePod is community-reported, not tested here.
Voice Control custom phrases and the Action Button (see the Home Assistant page above) can start
"Assist in app" on the phone.

## 4. Google Home, Nest and Gemini for Home

* **As an output**: add Nest Hubs and speakers (cast `media_player` entities) in section 1.
  Hubs work; some minis play only the chime. Test each.
* **As an input**: not possible. Google moved Nest speakers to Gemini for Home
  ([Google](https://support.google.com/googlehome/answer/18957422)) and there is no
  supported way to send a Nest speaker's request to Assist or UniHome AI; forum threads asking
  for it have no answer ([example](https://community.home-assistant.io/t/google-nest-speaker-routed-to-ha-assistant-openai/982796)).
  What works: expose entities to Google Assistant (Home Assistant's Google Assistant
  integration), then Google handles "turn on the lamp" itself. In the Google Home app a routine
  with a fixed phrase can start a script you exposed, for example a script calling `unihome.ai_command`
  with a fixed text; it cannot pass what you said.

## 5. XiaoAI

* **As an output (works)**: add the speaker under XiaoAI in section 1. UniHome calls the speaker's
  `play-text` action (the same as the `unihome.intelligent_speaker` service, `mode: play`). A model
  without `play-text` falls back to `execute-text-directive`, which makes XiaoAI answer the text
  itself, so the sentence may be read differently.
* **As an input**: "小爱同学" cannot be redirected to UniHome AI by a setting. The Mi Home app can
  start a device action from a spoken fixed phrase, but cannot forward what you said. A trigger-word
  bridge ("管家, ...") is being built in lane R12 xiaoai1. It is opt-in per speaker, polls the Xiaomi
  cloud records, and is not available until that lane is merged.

## 6. Simple commands without the model (fast path)

The text must be one command on one allowed device, plus polite words:

| Kind | Chinese | English |
| --- | --- | --- |
| on / off | `打开客厅灯`, `把风扇关掉`, `请帮我关闭空调吧` | `turn on the desk lamp`, `turn the fan off`, `switch off my heater` |
| brightness | `台灯亮度调到 50`, `台灯调到百分之五十` | `set the desk lamp brightness to 50%`, `dim the lamp to 30 percent` |
| temperature | `空调调到 26 度`, `把空调温度设为二十四` | `set the AC to 24 degrees`, `set the AC temperature to 25` |

Spoken Chinese numbers (`二十五`, `百分之五十`) are understood. If a room is said ("客厅的灯", "the living room lamp"),
it tells apart devices with the same name. A device with two switches, two devices with the same
name and no room, several devices in one sentence, questions ("灯开着吗"), relative changes
("亮一点"), "all lights" and anything with extra clauses go to the model instead.

Safety is unchanged. The step goes through the same validator as a model reply, so the device must
be allowed for AI, the value must fit the range and step, steps on risky devices (heaters,
cooking, locks, openers, valves, alarms, cameras) still wait for your confirm in the panel, and a
lock is never unlocked. It is audited as an AI action and can be undone. The per-device cooldown does
not hold a repeated spoken command back (the rate limit of 20 actions a minute still applies).
A simple command also works when no AI service is reachable. The steward and rules never use the
fast path. The result of a preview or a command carries `fast: true` when this path was used.

With **prefer local intents** on, Home Assistant answers many of these before UniHome AI is asked;
the fast path covers the rest (devices you did not expose to Assist, or names Assist does not know).

## Settings stored

`options["ai"]["voice"]`: `enabled`, `targets` (list of `{kind, id, name}`), `mode` (`first` or `all`),
`speak_answers`, `speak_alerts`, `tts_entity`, `quiet` (`{from, to}` as `HH:MM`). Admin websocket
commands: `unihome/ai_voice_get`, `unihome/ai_voice_set`, `unihome/ai_voice_test`,
`unihome/ai_pipeline_create`, `unihome/ai_voice_audit`, `unihome/ai_voice_fix`,
`unihome/ai_shortcut_recipes`. Spoken text is never logged or stored.
