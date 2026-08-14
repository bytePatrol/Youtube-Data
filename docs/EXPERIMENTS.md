# Experiments

## 2026-08-13: initial H.264 re-encode sweep

The first smoke test used one nearly full VV1 payload frame backed by 180,000
deterministic pseudorandom bytes (AES-256-CTR over a zero stream with fixed test
key and IV). The canonical source MP4 was encoded with libx264 at CRF 18 and the
medium preset. FFmpeg then decoded and re-encoded that MP4 once more with
libx264, the medium preset, yuv420p, and each CRF below.

| Second-generation CRF | Verified recovery | RS symbols corrected |
|---:|:---:|---:|
| 18 | yes | 0 |
| 23 | yes | 0 |
| 28 | yes | 0 |
| 32 | yes | 0 |
| 36 | yes | 0 |
| 38 | yes | 1 |
| 40 | yes | 0 |
| 42 | yes | 369 |
| 44 | no | first uncorrectable payload codeword |
| 46 | no | first uncorrectable payload codeword |
| 48 | no | first uncorrectable payload codeword |
| 50 | no | first uncorrectable payload codeword |

This is an initial one-frame local result, not a YouTube result or a reliability
claim. It does establish that the adaptive threshold plus spatially interleaved
RS(255,223) pipeline is active: errors begin appearing before recovery fails,
and the observed failure mechanism agrees with the codeword correction limit.
Multi-frame, alternate-GOP, bitrate-constrained, VP9, AV1, scaling, and real
platform measurements remain future work.

## 2026-08-13: 11.4 MB ZIP YouTube round trip

An 11,441,631-byte logical stream was encoded into 58 one-FPS source frames and
uploaded to YouTube. The 1080p H.264 playback rendition contained 348 frames:
58 unique VideoVault frame indexes and 290 duplicates, an exact sixfold cadence
expansion. All unique payloads recovered with zero corrected RS symbols and the
original SHA-256 matched:

```text
f6ec007aaca2739a5500db75ec67a32f3080b160667980a3e3402f3162d7824f
```

The original decoder demodulated and RS-decoded every duplicate before checking
its frame index, taking 334.0 seconds. Version 0.1.1 validates each robust header
first and skips payload work for an already recovered index. On the identical
348-frame download it decoded 58 payloads, skipped 290 duplicate payloads, and
finished in 57.28 seconds. This is a 5.83x wall-clock speedup with the same
verified output. A damaged first payload is not marked recovered, so later copies
remain eligible as automatic fallbacks.
