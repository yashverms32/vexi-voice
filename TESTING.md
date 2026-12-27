# How Vexi Voice was tested

Every test of the voice app so far, including the ones that failed. Times are US Eastern. "Live" means Yash, the owner, spoke to it with a real microphone and speakers. "Computer-made speech" means a voice model read the lines, so those numbers compare setups; they don't predict accuracy with a real voice. Server and project names are left out.

## Results at a glance

| What | Result | How it was measured |
| --- | --- | --- |
| End of recording to first sound | 1.3 to 2.8 s | 8 live questions, 25 Dec, after the CPU fix. 3 later questions took 4.3 to 5.7 s, around the time a trial was started on the server |
| Same, before the CPU fix | 4.6 to 11.7 s | 7 live questions, 25 Dec |
| CPU used while waiting for the wake phrase | from about 15 cores to 3% of one core | Measured on the laptop |
| Home server's name heard correctly, real voice | 10 of 10 | Live, 25 Dec, after the recognition fix |
| Server names heard correctly, computer voices | from 10 to 28 of 30 | Computer-made speech, `laptop/benchmarks/names.py` |
| Automated tests | 157 pass (100 laptop, 30 phone, 27 service) | 27 Dec |

The app also waits for 1 second of quiet before it ends a recording. That second is not in the times above.

Laptop: Intel Core Ultra 9 386H, 31 GB RAM, no separate graphics card, Windows 11.

## Live tests

| Date | Test | Result |
| --- | --- | --- |
| 24 Dec | iPhone Vocal Shortcuts: "Hey Vexi" and "Ok Vexi" | Pass. Both worked every time; attempts not counted |
| 24 Dec | Laptop trial with the stand-in phrase "Hey Jarvis", over a playing video | Pass, 10 of 10. Lowest score 0.58, cutoff 0.50 |
| 24 Dec | False starts while a video played | None, but the run was under 4 minutes. A full evening is still to do |
| 24 Dec | Typed question through the service to live server data | Pass |
| 24 Dec | Spoken-yes rule from the terminal: read a list, ask, send | Pass. The message arrived |
| 25 Dec | Setup check: settings, both speech models, wake detector, service, mic, speaker | Pass, 7 of 7 |
| 25 Dec | First spoken conversation, follow-up, message sent after a spoken yes | Pass, 2.0 to 5.8 s. Found problems 1 and 2 |
| 25 Dec | Second message to a project | Pass. Found problems 3 and 4 |
| 25 Dec | Wake phrase and question in one breath | Pass |
| 25 Dec | Interrupting Vexi while it speaks, over its own voice | Pass |
| 25 Dec | Mute | Pass |
| 25 Dec | "Hey Vexi", trained for this project | Works live. Found problems 5, 6 and 7 |
| 25 Dec | Unrelated speech overheard after an answer | Pass. It stayed quiet |
| 25 Dec | Speed after the fix | Pass, 1.3 to 2.2 s over 4 questions |
| 25 Dec | The home server's name after the recognition fix | Pass, heard correctly 10 of 10 times (counted by Yash over a few restarts). "Check" was heard as "trick" once, and Vexi refused and offered a status check. 1.3 to 2.8 s over the 4 questions timed |
| 25 Dec | False starts with "Hey Vexi", silent run of up to 43 minutes | None: 0 detections. Shorter than planned, and what was playing nearby is not recorded yet |
| 25 Dec | Control for the run above: saying "Hey Vexi" on purpose, same mode | Pass, so the microphone and detector do work in this mode. 16 detections, 15 accepted, 1 rejected by the second check (score 0.56). Accepted scores ran from 0.52 to 0.89, cutoff 0.50. Reliable in Yash's normal voice. Tries in an imitated accent were often missed; those misses were not counted |
| 25 Dec | Conversation around the time the speed trial was started on the same server | "Yeah" accepted as a yes, "Stop" ended it, the server's name was heard correctly. Slower: 4.3 to 5.7 s to first sound over 3 questions, one of them sending a message. Found problem 8 |
| 25 Dec | iPhone app's page in the laptop's browser | Working, as reported by Yash in a voice message through Vexi. Follow-ups and speed not recorded yet |

## Problems the live tests found

| # | What happened | Cause | Fix | Checked |
| --- | --- | --- | --- | --- |
| 1 | The wake phrase said during a follow-up got no answer | It was sent to Claude as a question | It now starts a fresh listen | Automated test |
| 2 | "The message was already sent", right after sending it | Claude misread the result of an approved action | Clearer result text | Live |
| 3 | "Yeah, go ahead" was not accepted as a yes | Approvals must match an exact list | Added natural phrases, still only as the whole phrase | Automated test |
| 4 | A project name was heard as a similar everyday phrase | Speech recognition prefers common words | Project names added as hints | Came back as problem 9 |
| 5 | Replies became 2 to 5 times slower with the new wake model | Its runtime kept a thread spinning on every core between checks | Limited to one thread, plus a test that fails if waiting uses much CPU | Live |
| 6 | A confirmation read a file path aloud, taking 9.6 s to start | The raw path was put in the sentence | It now says the note's title and time | Automated test |
| 7 | The home server's name, an unusual one, was heard as two or three ordinary words | Same as 4 | More hints, a wider search, and a note to Claude about usual mishearings | Live, 10 of 10 |
| 8 | A message changed meaning: "I just deployed it" became a claim that a whole project was deployed | Claude filled in what "it" meant | Not fixed yet. The read-back before sending is the safeguard | Open |
| 9 | The same project name was still misheard at times (25 Dec) | Whisper picks the more common phrase, and Claude didn't know the project names | Claude is now given the names and their usual mishearings, and asks when unsure | Live: messages to two projects were in the ten-question iPhone test |

Before any live test, a code review of the first version found 8 more problems, all fixed. Examples: speech lost while a slow speaker opened, and a microphone that didn't come back after being unplugged.

## Speech recognition comparison

30 clips: 5 sentences in 6 computer voices, with light noise. One sentence is a control made of ordinary words, to catch hints that make Whisper hear the server's name everywhere.

| Hints | Search width 1 | Search width 5 | Time per clip |
| --- | --- | --- | --- |
| None | 10 of 30 | 11 of 30 | about 0.4 s |
| Built-in names | 26 of 30 | 26 and 27 of 30 (two runs) | about 0.4 s |
| Built-in names plus the first extra hints | 26 of 30 | 28 of 30 | about 0.4 s |
| Built-in names plus example sentences (in use) | 28 of 30 | 28 of 30 | about 0.4 s |

**Project names, with much heavier noise.** 54 clips: 9 sentences in 6 computer voices. Hints lifted one name from 15 to 23 of 24 and another from 1 to 5 of 6, but a third stayed at 1 of 6. Stronger hints raised that to 3 of 6, but also turned an ordinary phrase into a project name more often (4 of 6 clips instead of 2), so they weren't used. Hearing alone can't settle it, which is why Claude gets the list too.

Run the names test again from `laptop/` with `.venv\Scripts\python benchmarks\names.py`. Put your own names in it first; these results came from the owner's names. The last row depends on HINT_WORDS in `.env`.

## iPhone app: speed of the server

Hearing and speaking run on the home server for the phone, so its speed was measured before building the app (`phone/trial.py`). Server: Intel Core i5-8250U from 2017, container limited to 2 and then 4 processor threads. Middle of 3 runs, computer-made questions. Goal: under 3 s for hearing plus a short answer.

| | Whisper, 1.6 s question | Voice, 2.3 s sentence | Voice, 6.3 s sentence | Hearing + short answer |
| --- | --- | --- | --- | --- |
| Full voice model, 2 threads | 0.92 s | 1.77 s | 5.13 s | 2.68 s, pass |
| Small voice model, 2 threads | 0.92 s | 1.88 s | 4.74 s | 2.79 s, pass |
| Full voice model, 4 threads (in use) | 0.74 s | 1.83 s | 4.32 s | 2.57 s, pass |
| Small voice model, 4 threads | 0.74 s | 1.62 s | 4.08 s | 2.36 s, pass |

Claude's own time comes on top. Three runs with 2 threads gave 2.63 to 3.02 s for the full model, so 4 threads help only a little. The small model saves about 0.2 s, so the phone uses the full one.

## iPhone app: practice conversation in a test browser

25 Dec. The real page ran in a test version of Chrome at iPhone size, with the real speech models and a stand-in for Vexi's answers. Computer-made speech was fed in as the microphone. This was not an iPhone test; that came later, below.

| Check | Result |
| --- | --- |
| Question, answer out loud, then listening again without a tap | Pass |
| Follow-up keeps the conversation | Pass |
| Unrelated speech after an answer | Pass, stays quiet |
| Message sent after a spoken "Yes" | Pass, sent once |
| No button, and no answer at all | Pass, nothing sent. The page didn't say so after a silence at first; now it does |
| Tap to stop her talking, typed question, "Never mind" | Pass |
| Server stopped and started again | Pass, says "Connection lost" and reconnects by itself |
| Last word to first sound | 2.9 to 3.7 s over 8 questions, including the 1 s of quiet and a pretend 1 s answer time. On a faster computer than the home server |
| Container with sign-in on | Starts healthy, uses 653 MB at rest. Refuses a visitor with no sign-in, a made-up sign-in, or the wrong address |

The page then got Yash's own design. The same practice conversation passed again. First sound came 0.1 to 0.7 s later than before, with the test browser drawing the animations on the same processor as the speech models. A real phone does its own drawing.

Code review also led to fixes before any live test, such as a disconnect that could have left a message waiting for a yes.

## iPhone app: live on the web

25 Dec. The app runs on the home server behind Cloudflare's sign-in, at an address on the public internet.

| Check | Result |
| --- | --- |
| Inside the server: container healthy, its own token accepted, a page request without a sign-in | Pass, refused with 401 |
| From outside without a sign-in: page, its files and the voice connection's address | Pass, all 4 sent to the sign-in page |
| First sign-in by Yash | Failed after the sign-in: Cloudflare error 1016, which means the DNS record's target could not be found |
| Second try, after checking that target | Pass, Yash reported that the web app works |
| 27 Dec, on the iPhone | Pass, Yash reported that the mobile web app works |
| 27 Dec, signing in with a different email address | Pass, refused |
| 27 Dec, an iPhone shortcut that opens the app | Pass |
| 27 Dec, saying "Hey Vexi" opens the app (Apple's Vocal Shortcuts) | Pass both locked and unlocked, as reported by Yash. Number of tries not recorded |
| 27 Dec, ten set questions on the iPhone, to be asked on mobile data with the ringer off (goal: 9) | 10 of 10, scored by Yash. The set covered server status, notes, saving a note, and a message each for "yes" and "no". The approved message was confirmed to have arrived. Wait time not recorded |

## What the automated tests cover

**Laptop (100).** No microphone, speaker or network service needed.
- Conversation flow: silence, follow-ups, interrupting while thinking or speaking, mute, quitting from every state.
- Approvals: asked in the right order, dropped if interrupted, never sent twice, and an uncertain result is reported as uncertain.
- Audio devices: unplugging and reconnecting, slow speakers, waking from sleep.
- Privacy: the microphone closes on mute, and a failed recording is discarded.
- Real models on computer-made speech: transcription, both wake detectors, and CPU use while waiting.

**Phone (30).** Uses a fake Vexi; one test runs the real speech models.
- Sign-in: Cloudflare's signature, the right person, expiry, and requests from other sites refused.
- Approvals: dropped on cancel, silence or a lost connection, never sent twice, and uncertain results reported.
- Limits: message sizes, recording length and number of connections.

**Service (27).** Uses a fake Claude and a fake tool server, so it costs nothing to run.
- Security: device sign-in, allowed host names, rate limits, body size limits, and keys kept out of error messages.
- Approvals: only an exact whole phrase counts, a yes expires, it works once, and another device can't approve.
- Spending: limits survive a restart and stop the next Claude call.
- Failures: Claude or the tools going down, empty replies, and an approved action always being reported.

Run them with `python -m pytest` in `laptop/` and `phone/`, and `npm test` in `service/`.

## Known limits

- **Accents.** The wake model was trained only on computer-made voices and often missed an imitated accent. Not yet tested with people who have that accent.

## Still to test

- "Hey Vexi" hit rate against a known number of tries, including across a room.
- False starts over a full evening (goal: at most 1). The longest run so far is under 45 minutes.
- "Hey Vexi" on the iPhone after a day, since some people report that Vocal Shortcuts stops responding.
