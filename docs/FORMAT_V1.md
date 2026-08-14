# VideoVault Format V1

Status: implemented proof-of-concept specification, version 1.0.

All multi-byte integers are unsigned, big-endian. Byte hashes are SHA-256.
Checksums are IEEE CRC-32 as implemented by `zlib.crc32`. Reserved bytes MUST be
zero when encoding and MUST be ignored when decoding. Byte and bit offsets start
at zero. Bits are rendered most-significant bit first.

## 1. VV1-BALANCED profile

| Property | Value |
|---|---:|
| Raster | 1920x1080 progressive grayscale |
| Source rate | 1/1 fps |
| Upload codec | H.264 in MP4, libx264 CRF 18 |
| Header band | rows 0..127 |
| Payload raster | rows 128..1079 (1920x952) |
| Payload modulation | black=0, white=1, one bit/pixel |
| Payload ECC | shortened RS(255,223) over GF(256), 32 parity bytes |
| Payload codewords/frame | 896 |
| Logical capacity/frame | 199,808 bytes |
| Encoded capacity/frame | 228,480 bytes |

V1 requires the decoded rendition to be exactly 1920x1080. The finder patterns
reserve space for later geometric recovery, but V1 does not rescale or rectify a
transformed frame.

## 2. Logical stream

The logical byte stream carried by sequential frames is:

```text
manifest A || packet 0 || ... || packet N-1 || manifest B || trailer
```

Manifest B MUST be byte-for-byte identical to manifest A. It provides a second
copy at the end of the stream. A decoder uses either valid copy and rejects two
valid but unequal copies. There is no visual EOF symbol. `stream_length` in every
frame header and the trailer length define the end exactly.

### 2.1 Binary manifest

The manifest is a 156-byte fixed prefix, three length-delimited UTF-8 strings,
then a four-byte CRC. Its `total_length` covers all of those bytes. The CRC is
computed over every manifest byte except the final CRC field.

| Offset | Size | Field |
|---:|---:|---|
| 0 | 4 | magic `VVM1` |
| 4 | 1 | major version = 1 |
| 5 | 1 | minor version = 0 |
| 6 | 2 | fixed prefix length = 156 |
| 8 | 4 | total manifest length |
| 12 | 4 | flags (0 in V1) |
| 16 | 16 | random file ID |
| 32 | 8 | creation time, Unix nanoseconds |
| 40 | 8 | original file size |
| 48 | 8 | stored payload size |
| 56 | 4 | maximum packet payload = 65,536 |
| 60 | 4 | packet count |
| 64 | 1 | compression: 0=none, 1=gzip |
| 65 | 1 | encryption: 0=none |
| 66 | 1 | hash: 1=SHA-256 |
| 67 | 1 | reserved |
| 68 | 2 | volume count = 1 |
| 70 | 2 | profile ID = 1 (`VV1-BALANCED`) |
| 72 | 32 | original SHA-256 |
| 104 | 32 | stored-payload SHA-256 |
| 136 | 2 | filename byte length |
| 138 | 2 | MIME-type byte length |
| 140 | 2 | encoder string byte length |
| 142 | 2 | reserved |
| 144 | 8 | total logical stream length |
| 152 | 4 | reserved |
| 156 | var | filename, MIME type, encoder strings |
| end-4 | 4 | manifest CRC-32 |

Strings MUST be valid UTF-8. A filename is a basename, not a path. V1 limits
each string to 65,535 bytes.

### 2.2 Packet

Stored payload bytes are divided into packets of at most 65,536 bytes. Each
packet is a 64-byte header followed immediately by `payload_length` bytes.

| Offset | Size | Field |
|---:|---:|---|
| 0 | 4 | magic `VVP1` |
| 4 | 1 | version = 1 |
| 5 | 1 | flags; bit 0 marks the final packet |
| 6 | 2 | header length = 64 |
| 8 | 16 | file ID |
| 24 | 4 | packet index, zero-based |
| 28 | 4 | total packet count |
| 32 | 8 | byte offset in stored payload |
| 40 | 4 | payload length |
| 44 | 4 | payload CRC-32 |
| 48 | 12 | reserved |
| 60 | 4 | header CRC-32 over bytes 0..59 |

Packet CRCs detect logical corruption after frame ECC and make packet failures
explicit. Packet order is derived from `packet_index`, never arrival order.

### 2.3 Trailer

The stream ends with a fixed 32-byte trailer.

| Offset | Size | Field |
|---:|---:|---|
| 0 | 4 | magic `VVE1` |
| 4 | 1 | version = 1 |
| 5 | 1 | flags = 0 |
| 6 | 2 | trailer length = 32 |
| 8 | 4 | manifest length |
| 12 | 4 | CRC-32 of all preceding logical-stream bytes |
| 16 | 4 | packet count |
| 20 | 4 | manifest CRC copied from manifest A |
| 24 | 4 | reserved |
| 28 | 4 | trailer CRC-32 over bytes 0..27 |

## 3. Frame raster

### 3.1 Header band

Rows 0..127 are divided into 8x8-pixel modules. The band contains 240 columns
by 16 rows of modules:

```text
0..15             16..223                                  224..239
+----------------+-----------------------------------------+----------------+
| left finder    | calibration + three header codewords   | right finder   |
+----------------+-----------------------------------------+----------------+
```

The two 16x16-module finders have a black outer border, a white inner border,
a black 8x8-module core, and one orientation module inverted in the right
finder. They are synchronization evidence, not user data.

The center is 208x16 modules = 3,328 bits = 416 bytes in row-major order:

- bytes 0..31: fixed calibration sequence `00` x8, `FF` x8, (`AA 55`) x8;
- bytes 32..159: header RS codeword copy 1;
- bytes 160..287: header RS codeword copy 2;
- bytes 288..415: header RS codeword copy 3.

Each copy protects a 112-byte frame header with 16 Reed-Solomon parity bytes.
The decoder measures mean luminance for known calibration 0 and 1 modules and
uses their midpoint as the threshold for both header and payload. At least one
header copy must pass RS decoding, structural validation, and CRC. If multiple
valid copies disagree, a strict decoder rejects the frame.

### 3.2 Frame header

The protected header data is exactly 112 bytes:

| Offset | Size | Field |
|---:|---:|---|
| 0 | 4 | magic `VVF1` |
| 4 | 1 | major = 1 |
| 5 | 1 | minor = 0 |
| 6 | 2 | header data length = 112 |
| 8 | 2 | profile ID = 1 |
| 10 | 2 | flags: bit0 first, bit1 last, bit2 manifest-start, bit3 manifest-end |
| 12 | 16 | file ID |
| 28 | 2 | volume index = 0 |
| 30 | 2 | volume count = 1 |
| 32 | 4 | frame index |
| 36 | 4 | total frame count |
| 40 | 4 | valid logical payload bytes in this frame |
| 44 | 4 | logical capacity = 199,808 |
| 48 | 8 | logical stream offset |
| 56 | 8 | total logical stream length |
| 64 | 4 | first overlapping packet or `FFFFFFFF` |
| 68 | 4 | last overlapping packet or `FFFFFFFF` |
| 72 | 4 | CRC-32 of valid logical payload |
| 76 | 2 | width = 1920 |
| 78 | 2 | height = 1080 |
| 80 | 2 | header rows = 128 |
| 82 | 2 | fps numerator = 1 |
| 84 | 2 | fps denominator = 1 |
| 86 | 1 | RS n = 255 |
| 87 | 1 | RS k = 223 |
| 88 | 1 | interleaver ID = 1 |
| 89 | 1 | compression ID (informational mirror) |
| 90 | 18 | reserved |
| 108 | 4 | header CRC-32 over bytes 0..107 |

### 3.3 Payload ECC, padding, and interleaving

Each frame takes up to 199,808 logical bytes. A short final slice is padded with
zero bytes to exactly 199,808 bytes; `payload_length` excludes this padding.
The padded data is split into 896 rows of 223 bytes. Each row is independently
encoded as RS(255,223), producing matrix `E[896][255]`.

To spread a localized raster error across codewords, physical bytes are emitted
column-major:

```text
E[0][0], E[1][0], ... E[895][0], E[0][1], ... E[895][254]
```

Those 228,480 bytes map MSB-first into the 1920x952 payload raster in row-major
pixel order. Decoding reverses this transpose before RS correction. Reed-Solomon
failures are fatal for that frame; V1 has no cross-frame erasure code.

## 4. Reconstruction and success

Frames may arrive out of order and may be duplicated. A decoder validates their
visual headers, groups by file ID, chooses one valid payload for each frame
index, sorts indexes, rejects any missing index, and concatenates only each
frame's declared valid bytes. It then validates the trailer, manifests, packet
CRCs and stored SHA-256, decompresses when required, and computes the original
SHA-256.

Recovery is successful only when the reconstructed size and original SHA-256
both match the manifest. A decoder MUST NOT write or report a verified output on
hash failure.

## 5. Version boundaries

V1 supports one volume and no encryption or cross-frame parity. The binary
fields are present so later versions can add those features without inferring
parameters from codec behavior or MP4 metadata. Critical metadata is carried in
the visual signal; MP4 metadata is never authoritative.
