# MediaPipe, for the calls' background blur

Copied as they are (Apache-2.0, `LICENSE`), not an npm dependency: the call page loads them itself, the relay serves
them to the guest (wrangler.toml `[assets]`) and Spark from its resources (`app://call/mediapipe/…`).

- `vision_bundle.mjs`, `wasm/vision_wasm_internal.{js,wasm}`: `@mediapipe/tasks-vision` 0.10.21 (npm pack, 21 Nov
  2026), the source-map line removed. The no-SIMD build is left out: every browser a guest would use has SIMD; without
  it the blur says it is not available and the call goes on.
- `selfie_segmenter.tflite`: Google's selfie segmenter, float16 (storage.googleapis.com/mediapipe-models/
  image_segmenter/selfie_segmenter/float16/latest), sha256 191ac952…6658b.
