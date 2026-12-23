An example of what `./bench profile` leaves (docs/profiling-subcommand-design.md). Open `profile.html`.

One session on a lab Pixel 8a (161 seconds of phone time): Gemma 4 E2B on LiteRT-LM v0.19.0, the CPU, long-context-1024-gen256.
The model file asks for a newer LiteRT-LM, and the logs in `phone/` carry the engine's warning; all five launches ended without an error.
The Cloud project and bucket read `$PROJECT` and `$BUCKET`; the phone's logcat is left out.
