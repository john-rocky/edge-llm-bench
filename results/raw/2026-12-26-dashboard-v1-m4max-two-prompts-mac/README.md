# LiteRT-LM's own benchmark with one repeated token and with a text as its prompt, on the GPU of an M4 Max

- 2026-12-26, LiteRT-LM v0.21.0, 1,024 tokens in and 256 out. The two rows of a model ran in turns, two launches each. They
  fill no cell of the tables (`forms=two-prompts`): they say how much the repeated token is worth.
- `FAILURES.txt`: the eight launches of Gemma 4 E2B and E4B did not start: the list of files for this set did not name
  these two. They ran later that day: `2026-12-26-dashboard-v1-m4max-two-prompts-gemma-mac`.
