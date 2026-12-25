# 2026-12-23: the 1,024 / 256 token task on a Windows laptop, 30 rows

LiteRT-LM v0.21.0 and llama.cpp b13368 on one laptop (Core Ultra 9 386H, RTX 5080 Laptop), 21:50 to 01:46 JST. Each row has four
launches, llama.cpp on the CPU three. A launch makes five passes, and its number is the middle one of passes 2 to 4. A row's number
is the middle one of its launches. The launch that built the engine's or the driver's caches is in no number.

## Launches that were made again

The job made 50 launches a second or third time, because another program or the network was busy beside them. Work beside a launch
takes it out of no number, so 44 of the 50 count like the ones that followed; each says why it was made again
(`conditions.madeAgainFor`) and what ran beside it. One of the 44 had a login to the laptop inside it (LiteRT-LM on the CPU, Qwen3
1.7B, 23:03), and its number says so. The other six built the caches: the first launch of six LiteRT-LM rows. They have a record
(`launchFirstEver`) and are in no number.

23 of the 50 are llama.cpp's. Its prompt and its reply are launches of their own, and only the one that was disturbed was made
again. So some of its runs hold a prompt or a reply alone.

Three numbers differ by more than 1 % from the ones that the last launches alone would give:

| Row | Speed | Last launches alone | All launches |
|---|---|---:|---:|
| llama.cpp, CPU, Qwen3 0.6B | reply | 77.48 tok/s (3) | 67.41 tok/s (4) |
| llama.cpp, CPU, Gemma 4 E4B | prompt | 332.9 tok/s (3) | 305.8 tok/s (4) |
| llama.cpp, CUDA, Qwen3 4B | reply | 131.5 tok/s (3) | 134.4 tok/s (5) |

In brackets: how many launches the number reads. In the first two rows the four launches fall into two groups of two, 57 and 78 to 80 tok/s
and 277 to 279 and 333 to 335 tok/s, and the middle lies between them.

The laptop is measured without an anchor row: no first row is compared with an earlier day before the list starts (`"anchor": null` in
`SESSION.json`).
