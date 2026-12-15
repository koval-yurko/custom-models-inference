# STT: the same speakers across chunks (design)

Status: approach decided by the user on 2026-12-14. Built, not deployed.

Update 2026-12-15 (user decision): the limit of STT-B is now 2 hours per request, and chunks stay for longer recordings. The proxy
and gateway times follow (STT-B README, "Time limits for long audio"). STT-A keeps 30 minutes.

## Goal

A client splits a recording of 2 to 3 hours into chunks. Each speaker keeps 1 label in all chunks.

## Approaches

| Approach | Result |
|---|---|
| Raise the limit to 3 hours | Best labels (Pyannote sees all voices together), but a request of 11 min or more and longer timeouts on the proxy, the gateway and the files service. Recommended by the agent, not picked |
| **Voice vectors in the answer, sent back with the next chunk** | **Picked by the user.** No state on the server, no timeout change. Each chunk matches the voices again, so a wrong match is possible at each chunk |

## Contract (`POST /v1beta/interactions`)

- Request: `transcription_config.speaker_vectors: true` (needs `diarization_mode: speaker`). It is off by default: a voice vector is biometric data, so an answer has it only on request.
- Answer: `speakers`, a list of `{"label", "id", "samples": [{"id", "embedding"}]}`. It has the speakers of the request first (also those who are silent in this chunk), then the new speakers.
- Next request: `known_speakers` = the `speakers` list of the last answer, unchanged, and `embedding_model` = `setup.diarization` of that answer.
- A known speaker with a `label` keeps it. New speakers continue after the highest `spk_<n>` of the request.

## Rules

1. The match is the speaker library match (`speakers.py`): cosine of at least 0.5, one to one, best first.
2. With labels in the request, the library margin rule (0.05 to the second best) is off. If chunk 1 splits 1 person into 2 labels, both are near the same voice. The margin rule would then make a new label in every chunk.
3. Each chunk where a speaker talks adds 1 vector, at most 10 per speaker. The match uses the mean.
4. A speaker without a usable vector stays in the list with empty `samples`, so no later speaker gets the same label.
5. The client sends the chunks in order, and adds the chunk start to the word times.

## Non-goals

- The files flow (`/v1beta/files/{id}/transcribe`) and the OpenAI route do not get the option.
- The engine does not split the audio and saves no vectors.

## Limits

- 2 hours (STT-A: 30 minutes) and 8 speakers per chunk, 100 speakers in total.
- Labels of past chunks do not change. If a later chunk shows that `spk_2` and `spk_4` are 1 person, the client must merge them.
- The thresholds are the start values of the speaker library. They are not tuned on chunks of a real recording.
