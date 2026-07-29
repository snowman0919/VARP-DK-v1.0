# G07 Workload and Reference Contract

Contract version: `1.0.0`

## Scope and claim boundary

G07 turns the G03 projection-workload plugins into a deterministic input and
correctness-reference engine for these complete INT8 geometries:

| Workload | K | N |
|---|---:|---:|
| `attention` | 1024 | 1152 |
| `lm_head` | 1152 | 4096 |
| `mlp` | 1152 | 6912 |

For each workload the engine emits complete `sequential` and `random`
request traces and exact signed-INT32 projection results. Supported claims
are limited to deterministic generation, exact RequestV1 payload tags,
agreement of the locked direct and replay algorithms, equality of
sequential/random results, and the explicitly defined order-stress metrics.

G07 makes no claim about neural-network accuracy, attention semantics beyond
the named projection shape, calibration, overflow outside this contract,
G06 payload correctness, RTL computation, physical memory contents, timing,
bandwidth, energy, or product performance.

The primary evidence seed is decimal `7`; the alternate seed is decimal
`19`. Manifests encode them as `0000000000000007` and
`0000000000000013`. Accepted seeds are JSON integers in `0..2^53-1`;
booleans are not integers. Data formulas use
`effective_data_seed = seed mod 256`, so G07 does not claim that every pair
of distinct accepted seeds produces distinct data.

## Bound identities and canonical JSON

The RequestV1 identity is contract version `2.0.0` and SHA-256
`7c9fcf3f32c210d8610d290f5121b7686378a8fe00ce66638f5081c46ebcdd05`.
Each of the three workload plugins is bound to API version `1.0.0` and
implementation version `1.0.0`.

`g07_contract_sha256` means SHA-256 of the exact bytes of this file in the
producer commit. Every generated manifest binds that hash and contract
version `1.0.0`. The clean-source manifest additionally binds the producer
commit.

Every JSON artifact called canonical by this contract is encoded as exactly
one UTF-8 line made by JSON object-key lexical sorting, compact separators
`,` and `:`, ASCII escaping enabled, no NaN or Infinity, followed by one LF.
Schemas are closed: unknown or missing fields are errors. Hexadecimal
digests are exactly 64 lowercase characters; seed strings are exactly 16
lowercase hexadecimal characters. JSON integer fields reject booleans.

## Locked RequestV1 stream

The source stream is the complete G03 plugin stream with `batch=1`,
`tile_k=16`, `tile_n=4`, `request_bytes=128`, `element_bytes=1`, and
`dtype=int8`. All three locked N values are divisible by four. Define:

```text
tiles = N / 4
chunks = (K * 4) / 128
tile_stride = K * 4
request_id = tile * chunks + burst
address = tile * tile_stride + burst * 128
```

For `tile=0..tiles-1` and `burst=0..chunks-1`, the canonical RequestV1 fields
are exactly:

```text
request_id=request_id       sequence_id=request_id
address_bytes=address       length_bytes=128
tile_id=tile                stream_id=0
burst_index=burst           burst_count=chunks
operation=0                 traffic_class=0
flags=1 iff burst+1=chunks, otherwise 0
reserved=0
```

Plugin emission order is increasing `(tile, burst)` and therefore increasing
request ID. `sequential` preserves this order. Reordering changes only record
order; it never changes a RequestV1 bit or tag.

| Workload | tiles | chunks/tile | requests | trace bytes/mode | result bytes/mode |
|---|---:|---:|---:|---:|---:|
| `attention` | 288 | 32 | 9216 | 368640 | 4608 |
| `lm_head` | 1024 | 36 | 36864 | 1474560 | 16384 |
| `mlp` | 1728 | 36 | 62208 | 2488320 | 27648 |

Every trace record is exactly 40 bytes: the 32 little-endian bytes returned
by `Request.pack()`, followed by the payload tag as unsigned 64-bit
little-endian. There is no binary header.

A valid trace contains each canonical request ID exactly once, has no other
ID, and matches all canonical RequestV1 bits and its payload tag. Validation
uses a bitset or equivalent bounded structure to prove uniqueness,
completeness, and conservation; count equality alone is insufficient.

## Payload and FNV-1a

For request-relative byte offset `o=0..length_bytes-1`, the unsigned payload
byte is:

```text
(seed + address_bytes + o * 0x9e3779b1) mod 256
```

The payload tag is FNV-1a-64 over those bytes in increasing offset order.
It starts at offset basis `0xcbf29ce484222325`. For each byte it performs
`hash = ((hash xor byte) * 0x100000001b3) mod 2^64`. The hexadecimal KATs
below show the tag as a numeric 16-digit value; the trace stores that value
little-endian.

Unsigned data bytes become signed INT8 by subtracting 256 when the value is
at least 128. For input index `k`, the unsigned activation byte is:

```text
((seed xor 0xa5a5a5a5a5a5a5a5) + k * 0x45d9f3b) mod 256
```

The xor precedes the addition. Arithmetic before selecting the low byte is
unsigned 64-bit wraparound.

## Random order

`random` is a full Fisher-Yates permutation and never calls a
language-global random generator. SplitMix64 uses unsigned 64-bit
wraparound:

```text
state = state + 0x9e3779b97f4a7c15
z = state
z = (z xor (z >> 30)) * 0xbf58476d1ce4e5b9
z = (z xor (z >> 27)) * 0x94d049bb133111eb
value = z xor (z >> 31)
```

The initial state is `seed xor workload_domain`. Domains are FNV-1a-64 of
the exact UTF-8 workload name using the constants and order above:

| Workload | Domain |
|---|---:|
| `attention` | `0xbe5506cb0bb8f779` |
| `lm_head` | `0xf18ac3915614bead` |
| `mlp` | `0x07fe5b19175ebdc4` |

Starting with IDs `[0,1,...,count-1]`, for `i=count-1,count-2,...,1`, consume
one SplitMix64 value and swap positions `i` and `value mod (i+1)`. The loop
includes `i=1`, consumes exactly `count-1` transitions, and consumes none
for `i=0`.

The order digest is SHA-256 over IDs in trace order encoded as contiguous
unsigned 32-bit little-endian integers. It is distinct from the trace
digest. A `perm10` KAT below is the result of running this algorithm on the
ten-element list with a newly initialized workload/seed state; it is not a
prefix of the full-size permutation.

## Direct reference

The direct algorithm is parameterized by primitive `K`, `N`, `tile_n=T`,
and `request_bytes=R`. Define
`tile_stride = ceil((K*T)/32)*32`. For output `n` and input `k`, define:

```text
t = n // T
c = n % T
L = c * K + k
q = L // R
o = L % R
A = t * tile_stride + q * R
weight_u8 = (seed + A + o * 0x9e3779b1) mod 256
```

Convert `weight_u8` and the activation byte to signed INT8, then compute:

```text
output[n] = sum(k=0..K-1, activation[k] * weight[n,k])
```

The direct implementation receives only primitive workload name, K, N,
tile_n, request_bytes, and seed. Its module may import only the Python
standard library. It must not import or call RequestV1, a workload plugin,
trace production/decoding, or the replay implementation. Tests inspect this
boundary and mutate the producer/replay path to demonstrate that the direct
result is unaffected.

Accumulation uses unbounded or provably wider-than-INT32 signed integers,
with no wrap and no saturation. Before serialization every result is
range-checked, then written as a contiguous signed 4-byte little-endian
integer. The analytic magnitude bound is
`K * 128 * 128 <= 18,874,368 < 2^31`.

## Independent replay reference

The replay module may import only the Python standard library. It must not
import or call the direct module, RequestV1, a workload plugin, or producer
trace helpers. It decodes all twelve fields directly from the 256 packed
little-endian bits using the RequestV1 bit offsets and masks. It checks the
fixed field equations above, length, address, flags, tag, dense identity,
uniqueness, completeness, and conservation before accepting a result.

For each decoded record and payload offset `o`, independently regenerate the
payload byte. Define:

```text
local = burst_index * R + o
valid_columns = min(T, N - tile_id * T)
valid_bytes = K * valid_columns
column = local // K
k = local % K
global_n = tile_id * T + column
```

Only offsets with `local < valid_bytes` contribute; aligned padding still
participates in the payload tag but not the dot product. Replay accumulates
`activation[k] * signed(payload[o])` into `global_n` using wide integers and
applies the same explicit INT32 range check only at serialization.

Tests enforce the import boundary and include mutations for field bits,
record order, missing/duplicate IDs, tag bytes, padding, payload generation,
and direct/replay disagreement. The non-divisible fixture below makes the
padding rule executable.

The direct result is computed once per `(workload,effective_data_seed)` and
reused for sequential/random comparison. Replay runs separately for each
trace. The required bound is `O(records + K*N)` time and
`O(records + N + K)` memory; a full K-by-N matrix is forbidden.

## Closed artifact manifests

A trace manifest has exactly these fields:

```text
schema_version artifact_kind g07_contract_version g07_contract_sha256
request_contract_version request_contract_sha256
workload_plugin_api_version workload_plugin_implementation_version
workload k n tile_k tile_n request_bytes record_size tile_count
chunks_per_tile request_count seed_hex effective_data_seed order
byte_count sha256 order_sha256
```

Locked values include `schema_version="varp.g07.trace.v1"`,
`artifact_kind="trace"`, `record_size=40`, and `order` in
`{"sequential","random"}`. `sha256` hashes the complete binary trace.

A result manifest has exactly these fields:

```text
schema_version artifact_kind g07_contract_version g07_contract_sha256
request_contract_version request_contract_sha256
workload_plugin_api_version workload_plugin_implementation_version
workload k n tile_k tile_n request_bytes result_element_bytes result_count
seed_hex effective_data_seed order byte_count sha256 direct_sha256
replay_sha256 samples minimum maximum sum
```

Locked values include `schema_version="varp.g07.result.v1"`,
`artifact_kind="result"`, `result_element_bytes=4`, and the same two order
values. `samples` is an array of exactly five closed objects with fields
`index,value`, at indices `[0,1,N//2,N-2,N-1]` in that order. Direct,
replay, sequential, and random result hashes must all equal `sha256`.
`minimum`, `maximum`, and `sum` cover all N signed results.

The alternate-seed record is canonical JSON with schema version
`varp.g07.alternate.v1`, the two contract identities, seed fields, and a
closed `artifacts` array. It contains one closed entry for every logical
trace and result artifact: fields `artifact_kind,workload,order,byte_count,
sha256,order_sha256`; result entries use their trace's order digest. Thus it
binds six alternate traces and six alternate results even though their full
binary bytes are regenerated during validation rather than retained.

The correctness record separately stores, for each workload/order, stage
names `direct` and `replay`, their result digests, agreement boolean, input
trace digest, and replay conservation counts. A stage log records direct and
replay start/pass independently. No single shared function may supply both
recorded digests.

## Determinism and stress gates

For every locked workload/order, two isolated primary-seed generations must
produce byte-identical trace, trace manifest, result, and result manifest.
Sequential/random traces must have the same record set, random order must
differ from sequential, and their result bytes must agree. Primary seed 7
and alternate seed 19 must differ in every trace digest, random order digest,
and result digest. Sequential order digests are seed-independent.

Python hash randomization, PID, wall clock, locale, filesystem enumeration,
absolute host paths, and generation directory must not influence generated
bytes.

For a random trace with position `p`, ID `id[p]`, and address `addr[p]`,
the bounded stress summary has exactly:

```text
fixed_points = count(p where id[p] = p)
displacement_sum = sum(abs(p - id[p]))
displacement_max = max(abs(p - id[p]))
backward_address_steps = count(p=0..count-2 where addr[p+1] < addr[p])
max_abs_address_jump = max(abs(addr[p+1] - addr[p]))
```

No distributional or performance interpretation is attached to these
descriptive integers.

## Normative KATs

Tags below are numeric FNV values. Packed request hex is the 32-byte
little-endian RequestV1 byte sequence.

| Workload | first packed request | last packed request |
|---|---|---|
| `attention` | `0000000000000000000000000000000080000000000000000000000020000000` | `ff230000ff23000080ff110000000000800000001f01000000001f0020001000` |
| `lm_head` | `0000000000000000000000000000000080000000000000000000000024000000` | `ff8f0000ff8f000080ff47000000000080000000ff0300000000230024001000` |
| `mlp` | `0000000000000000000000000000000080000000000000000000000024000000` | `fff20000fff20000807f79000000000080000000bf0600000000230024001000` |

For all three workloads, seed 7 has first/last tags
`ce60e940c1b31da5`/`482023f55674e1a5`; seed 19 has
`1362f091a1f09ea5`/`c929b04803c954a5`.

Primary seed 7:

| Workload | sequential trace SHA-256 | random trace SHA-256 | sequential order SHA-256 | random order SHA-256 | result SHA-256 |
|---|---|---|---|---|---|
| `attention` | `d71eb02cbc96ef689cd32bc13775522b18b6a52573449731ad3cbd68691d7cd3` | `8c2f29e99b88bab8de8422c4dffdcc2fd397b727cdc9d4843d2acedfafca9715` | `c97eaee0ceb2aae4ee049214d6045db0566dfde376d1608a4135c36b83b672ed` | `1b05f47b0b9e34d41ddd4db80292ec0d120e058746f1dc4c373f66066a3646d9` | `99e462f0c303754352766c419feb5129d826f273070ad0ebb00a56db30de304b` |
| `lm_head` | `630ad3fdef1b84bd7bf1b4afbf61667011a6cc5dd6cfd4f033f7b1886795bf44` | `9943d683156dcf61471476a0e154d25afd23597181981c5607c69bd1d3c70e11` | `c423fd383a6240c90a1e5e4c83c6000043913b355923e66b026d10758e148864` | `ff779d6f179463a4ea22ba808fd00f421af476c4ed5201c08b3909a8ecde1495` | `ffe39333c22662607d80b7ebafc34dcdc47c4440d88d9b2de1d3e6c5eba37eb4` |
| `mlp` | `58f562dea3f46e45cd5fcb4c3217f6326e20e09a3a3aa03989ee5a15ea745b12` | `394ab4d75d35fc1bbf463e94a8abcac2afd6a66a7c5c5a41d65e52dd5f01c77d` | `78dfa488e3c652c389e71a853195f3b98a041ff22d0aa23c5b1d0543f54aace3` | `dfa92b5ff1ec9de3cbe8b135a772988a91b5cd7584eda13ae0a0b2f0eb84c343` | `04d327375c7aea6ba0c0880fdad318764bbc922b4abd1db9617c3108665eba49` |

Alternate seed 19:

| Workload | sequential trace SHA-256 | random trace SHA-256 | sequential order SHA-256 | random order SHA-256 | result SHA-256 |
|---|---|---|---|---|---|
| `attention` | `750ccbd7ac8e0be7c23c46a61f6102f88d8355e9bdbd15432034f4a53651620e` | `be1a485c5707100756521d7fdc589dc524a7683af0b157a83d3a01ff1b112f46` | `c97eaee0ceb2aae4ee049214d6045db0566dfde376d1608a4135c36b83b672ed` | `aa7210fb0241722a290656b9eae2e014e3b96c7eba11a85d9a3ffd9568582aa9` | `bb23954c895e10d62e1f539c6d9aac8422c12a35e970a6c101adfcbead88a7f6` |
| `lm_head` | `6eaf18c3aa090970085dc211620f8f0fbdd4a4ad5f21a5e0906d5e7d229f351d` | `d8fda893cbd5ead036a48de4bc0e09369f5f389753c1112dd710764c9f925ec2` | `c423fd383a6240c90a1e5e4c83c6000043913b355923e66b026d10758e148864` | `324e10962591ca45e20804cbd739784d8dadd0c1552e6c6c119287559faa9262` | `662b0dab7c8197d87600f3029f79c0900ce0fa2c49e0abbd857fe7bfb25b86f1` |
| `mlp` | `c27de77896ae1ea03977d2f8ffe2c8f7ffeae998ff55ed1fc63768791a2e194d` | `deb8460126611dddf33b7abbfdd2a539594bffff68089bd2217913b5cc75ad09` | `78dfa488e3c652c389e71a853195f3b98a041ff22d0aa23c5b1d0543f54aace3` | `40c9412d6cc8c878cc0f61216852799ce42e3d0f316b39ee988e960cee52f8d5` | `fd35fb93341a205152382cb3204a6bbb507fd2307d75d2dfb9d56ea11889f637` |

SplitMix and ten-element permutation KATs:

| Seed | Workload | first four SplitMix values | perm10 |
|---:|---|---|---|
| 7 | `attention` | `f8929f6953366fb2,becbe4b5385f9a39,843039173987fbd1,616b2c0e60e79343` | `[3,7,0,5,2,8,9,1,6,4]` |
| 7 | `lm_head` | `3a015feb3bc09958,c09098cf09920e3c,f9ea8f3390a85400,3c799d33fd6ffc37` | `[9,5,7,1,3,4,2,8,0,6]` |
| 7 | `mlp` | `d84c62e990759094,1b17551c738c504f,f0751485a6c19810,f12c8574d2c4dd3d` | `[8,4,7,9,3,5,2,0,1,6]` |
| 19 | `attention` | `89405a746488a545,0f125d86b1d7f861,6586880b9affdf68,a09c6a51240f2464` | `[6,9,3,5,1,2,8,0,4,7]` |
| 19 | `lm_head` | `fb37fb2eeb88da4b,21c59359d2f7f3ea,4cf88c44cccf7808,d61c6474111ba3a2` | `[2,6,9,5,1,3,4,0,8,7]` |
| 19 | `mlp` | `a3261daaab9ce1f7,b0f370089f42391f,cc93225c4077f6c7,62b2884db7e9991c` | `[1,0,2,4,8,5,3,7,6,9]` |

Result and random-order summaries:

| Seed | Workload | samples at `[0,1,N//2,N-2,N-1]` | min | max | sum | fixed | displacement sum | displacement max | backward steps | max address jump |
|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 7 | `attention` | `[582656,582656,582656,582656,582656]` | 582656 | 582656 | 671219712 | 0 | 27962664 | 9125 | 4707 | 1161600 |
| 7 | `lm_head` | `[598400,-881792,598400,598400,-881792]` | -881792 | 598400 | -580386816 | 2 | 454431656 | 36753 | 18400 | 4681728 |
| 7 | `mlp` | `[598400,-881792,598400,598400,-881792]` | -881792 | 598400 | -979402752 | 2 | 1292739970 | 62013 | 31139 | 7938816 |
| 19 | `attention` | `[1238016,1238016,1238016,1238016,1238016]` | 1238016 | 1238016 | 1426194432 | 2 | 28246986 | 9183 | 4604 | 1172224 |
| 19 | `lm_head` | `[1466496,-966528,1466496,1466496,-966528]` | -966528 | 1466496 | 1023934464 | 0 | 453013888 | 36787 | 18480 | 4691584 |
| 19 | `mlp` | `[1466496,-966528,1466496,1466496,-966528]` | -966528 | 1466496 | 1727889408 | 0 | 1292823634 | 62021 | 31129 | 7939072 |

The required padding fixture uses `K=3`, `N=5`, `tile_n=4`, `tile_k=1`,
`request_bytes=32`, `batch=1`, and seed 7. It has two records:

```text
0000000000000000000000000000000020000000000000000000000001001000
0100000001000000200000000000000020000000010000000000000001001000
```

Their numeric tags are `dc9537d9086c0dc5` and `29ab927e3c82f985`.
The five results are `[4382,2387,-5752,-7747,-5122]`, whose packed result
SHA-256 is
`78b4db13d52ebbedd4858be0c205c8bf6c03922712a42fe8fefc5c4964eceb24`.

## Evidence and validation gate

The clean evidence bundle at `results/runs/g07-workload-reference/` contains:

```text
artifacts/{workload}/{sequential,random}.{trace,result}.bin
manifests/{workload}/{sequential,random}.{trace,result}.json
processed/workload_summary.json
processed/stress_summary.json
processed/correctness.json
processed/determinism.json
processed/alternate_seed.json
samples/result_samples.csv
logs/stages.jsonl
environment.json
clean_source_manifest.json
report.md
claim_audit.md
checksums.sha256
```

The six full traces, six result files, and twelve manifests use primary seed
7. Alternate seed 19 is retained as the closed digest record and is fully
regenerated during validation. `checksums.sha256` covers every other regular
file exactly once, with lexical relative paths and no self-entry.

The producer runs from a clean `git archive` of a committed source tree.
Validation, also runnable from an independent clean archive, checks the
closed schemas, contract and producer blobs, exact checksum inventory,
all normative counts/KATs, direct/replay stage separation, conservation,
stress definitions, samples, aggregates, and every retained digest. It
regenerates all primary and alternate trace/result bytes into a temporary
directory and compares them without trusting recorded summaries.

The validator must reject malformed sizes; unknown, duplicate, missing, or
altered requests; changed order or tag; padding misuse; manifest identity,
geometry, seed, count, byte-count, or digest mismatch; result range, sample,
aggregate, or digest mismatch; direct/replay or sequential/random
disagreement; nondeterminism; unknown JSON fields; non-finite constants;
booleans in integer fields; missing checksum entries; and extra unchecked
files.
