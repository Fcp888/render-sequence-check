# render-sequence-check

[![CI](https://github.com/Fcp888/render-sequence-check/actions/workflows/ci.yml/badge.svg)](https://github.com/Fcp888/render-sequence-check/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)

**Catch missing, truncated, corrupt, or mismatched render frames before you composite a 1,000-frame sequence.** Software-agnostic (Blender, After Effects, Nuke, ComfyUI) · Zero mandatory runtime dependencies · Read-only.

**在合成前一键查出渲染帧序列里的漏帧、坏帧、截断帧、分辨率/通道混用与重复帧号。** 独立于 Blender/AE/Nuke/ComfyUI，纯标准库零强制依赖，绝不修改或补造原文件。

[English](#english) · [中文说明](#中文说明) · [MIT](LICENSE)

![render-sequence-check offline HTML timeline report](docs/report.png)

## English

### Quick start

```sh
python -m pip install .
render-sequence-check demo ./demo-seq
render-sequence-check scan ./demo-seq --start 1 --end 60 --report timeline.html
render-sequence-check scan ./renders --ext png,tif --decode --check-duplicates --json
```

Exit codes: `0` = healthy sequence, `1` = defects/warnings found (ready for render-farm CI gates), `2` = CLI or I/O error.

### What it checks

- **Missing frames**: Compressed ranges (e.g. `12-14, 27`). Always pass `--start`/`--end` to catch missing head or tail frames.
- **Structural corruption** (zero dependencies): PNG signature + per-chunk CRC-32 + `IHDR`/`IDAT`/`IEND`, JPEG `SOI`/`SOF`/`SOS`/`EOI`, TIFF `II`/`MM` IFD bounds, WebP `VP8X`/`VP8L`/`VP8 ` headers, BMP payload size. Pass `--decode` to run a full Pillow pixel decode when Pillow is installed.
- **Sequence consistency**: Zero-byte files, duplicate frame numbers (e.g. `shot_0045.png` + `shot_45.png`), resolution mismatches, channel/alpha mismatches (`RGBA` mixed into `RGB`), padding inconsistencies, tiny byte-size outliers (`< 10%` of median), and optional `--check-duplicates` SHA-256 stuck-frame checks.
- **Offline HTML timeline report**: Zero-CDN dark-mode frame grid with hover metadata, strict CSP (`default-src 'none'`), and full HTML escaping.

### Limits

- Read-only by design: never deletes files or copies neighbor frames to hide real gaps.
- BigTIFF and EXR decoding are not yet parsed by the stdlib header reader.
- `--decode` uses Pillow if installed; without Pillow, checks remain header/CRC/terminator-based.

## 中文说明

```powershell
python -m pip install .
render-sequence-check demo .\demo-seq
render-sequence-check scan .\demo-seq --start 1 --end 60 --report timeline.html
```

- **漏帧与首尾缺失**：自动压缩缺帧区间（如 `12-14`）；配合 `--start` / `--end` 防止漏掉片头或片尾缺帧。
- **零依赖结构校验**：不依赖 Blender 或 FFmpeg，纯标准库检查 PNG（逐块 CRC-32、`IDAT`/`IEND`）、JPEG（`SOF`/`SOS`/`EOI`）、TIFF、WebP、BMP；本机装有 Pillow 时可加 `--decode` 做完整像素解码。
- **一致性与卡帧检查**：识别零字节、重复帧号、分辨率不一致、通道/Alpha 不一致（如 `RGBA` 混入 `RGB`）、补零位数不统一、体积异常偏小（中位数 10% 以下），以及可选 `--check-duplicates` SHA-256 相邻重复帧检测。
- **离线时间轴报告**：单文件 HTML 零外链，严格 CSP 与 HTML 转义，红/黄/绿帧网格一眼定位坏帧区间。退出码 `0` 健康、`1` 检出异常、`2` 参数或读取错误。

## Development / 测试

```sh
python -m unittest discover -s tests -v
```

[MIT](LICENSE) © Fcp888
