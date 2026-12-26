# Sarvam notes

Checked against docs.sarvam.ai on 25 Dec 2026. Check the live docs again before writing each call.
Python package: `sarvamai`. Key: `SARVAM_API_KEY`, kept on the server only. The browser must never see it.

## Speech to text
- `client.speech_to_text.transcribe(...)`, model `saaras:v4`
- `mode`: `transcribe`, `translate`, `verbatim`, `translit` or `codemix`. Compare `codemix` and `transcribe` on real recordings, then pick one.
- `language_code`: leave out to detect it. Malayalam is `ml-IN`.
- `keyterms`: up to 50 words. Send all active products first, then recent customers.
- 30 seconds at most per request, so stop recording at 25.
- Accepts WebM, MP4/M4A, WAV, MP3 and others. Phones record in different formats, so test iPhone and Android.

## Understanding
- `POST https://api.sarvam.ai/v2/chat/completions`, or `client.chat.completions_v2(...)`
- Model `sarvam-105b`. `sarvam-105b-conversations` is the other one to try if replies are slow.
- Use `response_format` with type `json_schema` so the fields always have the same shape.
- Still check every field in our code. A correct shape can hold a wrong value.
- Reasoning counts towards `max_tokens`. Use a low setting if the model allows it.

## Speaking
- `client.text_to_speech.convert(...)`, model `bulbul:v4-flash`
- Set `language_code` and `speaker`. Pick a voice from the Voices page in the docs. A wrong voice name returns an error listing the right ones.
- 2,500 characters at most. Returns base64 audio in `audios`.
- Write Malayalam words in Malayalam script. It sounds better.
- If the voice fails, show the text. Never block saving an order because of audio.
