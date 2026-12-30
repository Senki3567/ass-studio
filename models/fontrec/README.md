---
license: apache-2.0
library_name: onnx
pipeline_tag: image-feature-extraction
language:
  - mul
inference: false
tags:
  - onnx
  - computer-vision
  - font-recognition
  - typography
  - image-embeddings
---

# fontrec (ONNX)

**fontrec** is an image-to-embedding model for recognizing fonts from cropped single-line text images across Latin and CJK scripts (`latin`, `ja`, `ko`, `zh`).

Upstream PyTorch model: [`seproDev/fontrec`](https://huggingface.co/seproDev/fontrec) (~88.1M params).
ONNX export mirrored in this manifest: [`luudanmatcuoi/fontrec-onnx`](https://huggingface.co/luudanmatcuoi/fontrec-onnx) (Apache-2.0).

## Variants

| Variant | Filename | Size | SHA-256 |
|---|---|---:|---|
| `fp16` (default) | `fontrec_fp16.onnx` | 176,394,892 B | `33e17dd7cb1c4519074aa2552b815355569249b97e7e8b9d793acd426dc6f73a` |
| `q8` | `fontrec_q8.onnx` | 88,989,819 B | `47fc330cae5d131c7c21c7bd9156b96e89342cd93c899030c2da859c923370af` |

Override the resolved weight path via `ASS_STUDIO_FONTREC_MODEL`.

## Model I/O

**Input**

- `image` — `uint8`, shape `(B, 128, 512, 3)` RGB

**Preprocessing**

1. If crop is tall/vertical (`height > 1.4 * width`), rotate 90° counter-clockwise.
2. Scale preserving aspect ratio to height `128` (`INTER_AREA` when downscaling, `INTER_CUBIC` when upscaling).
3. If scaled width `<= 512`, pad right with the border mean RGB value.
4. Otherwise slice into overlapping `512`-px wide windows (stride `<= 256` px).

**Output**

- `embedding` — `float32`, shape `(B, 512)`, L2-normalized per window; average across windows and L2-normalize to get a single unit vector per crop/font.

## Reference Texts

Matches `seproDev/fontrec` `REFERENCE_TEXTS` rendered black-on-white with an 8 px margin at sizes `48` and `96`:

- `latin`: `["Hamburgefonstiv", "THE QUICK BROWN FOX", "Quirky Jaguar Rugby 1479&@"]`
- `ja`: `["あいうえおかきくけこ", "東京駅で待ってるアイウ", "さきふそらり言令直骨"]`

## License

Apache-2.0.
