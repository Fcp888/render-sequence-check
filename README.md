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
# Optional: enable pixel-level --decode for PNG/JPEG/TIFF/WebP/BMP
python -m pip install ".[full]"
render-sequence-check demo ./demo-seq
render-sequence-check scan ./demo-seq --start 1 --end 60 --report timeline.html
render-sequence-check scan ./renders --ext exr,tif,tiff --report renders.html
render-sequence-check scan ./renders --ext png,tif --decode --check-duplicates --json
```

Exit codes: `0` = healthy sequence, `1` = defects/warnings found (ready for render-farm CI gates), `2` = CLI or I/O error.

### What it checks

- **Missing frames**: Compressed ranges (e.g. `12-14, 27`). Always pass `--start`/`--end` to catch missing head or tail frames.
- **OpenEXR** (`.exr`, new in 0.2.0) checks the magic, version, flags, attribute sizes and header terminators. Dimensions come from the inclusive `dataWindow`. JSON and frame tooltips show channel mode (e.g. `RGBA HALF`), compression and layout. Multipart files are checked across part headers and summarized using the first part. EXR checks stay header-only with `--decode`.
- **TIFF and BigTIFF** (`.tif`, `.tiff`) support both byte orders. The reader checks the first image directory and field bounds, including 64-bit offsets and counts, and reads dimensions, samples and bit depth.
- **Other structural checks** cover PNG signature, per-chunk CRC-32 and `IHDR`/`IDAT`/`IEND`, JPEG `SOI`/`SOF`/`SOS`/`EOI`, WebP `VP8X`/`VP8L`/`VP8 ` headers and BMP payload size.
- **Sequence consistency**: Zero-byte files, duplicate frame numbers (e.g. `shot_0045.png` + `shot_45.png`), resolution mismatches, channel/alpha mismatches (`RGBA` mixed into `RGB`), padding inconsistencies, tiny byte-size outliers (`< 10%` of median), and optional `--check-duplicates` SHA-256 stuck-frame checks.
- **Offline HTML timeline** filters sequences, frame cells and findings together. **Errors** includes missing frames. **Missing frames** isolates gaps. **Warnings** includes frames that also have errors. Choose **All frames** to reset. Totals always cover the full scan. The report uses CSS only, escapes HTML and loads no external assets (`default-src 'none'`).

### Limits

- Read-only by design: never deletes files or copies neighbor frames to hide real gaps.
- Header checks cannot verify every pixel. For supported formats, `--decode` adds a pixel decode when Pillow is installed.

## 中文说明

```powershell
python -m pip install .
# 可选：为 PNG/JPEG/TIFF/WebP/BMP 启用像素级 --decode 检查
python -m pip install ".[full]"
render-sequence-check demo .\demo-seq
render-sequence-check scan .\demo-seq --start 1 --end 60 --report timeline.html
render-sequence-check scan .\renders --ext exr,tif,tiff --report renders.html
```

- **漏帧与首尾缺失**：自动压缩缺帧区间（如 `12-14`）；配合 `--start` / `--end` 防止漏掉片头或片尾缺帧。
- **OpenEXR**（0.2.0 新增）校验 `.exr` 的魔数、版本、标志位、属性长度和头部结束符。按 `dataWindow` 的首尾坐标计算宽高。JSON 和帧悬浮提示显示通道模式（如 `RGBA HALF`）、压缩方式和存储布局。多部件文件逐个检查头部，按第一个部件汇总。加上 `--decode` 时，EXR 仍只检查头部。
- **TIFF 与 BigTIFF** 支持大端和小端的 `.tif`、`.tiff` 文件。检查首个图像目录及字段边界，支持 64 位偏移和计数，读取分辨率、通道数和位深。
- **其他结构校验** 包括 PNG 逐块 CRC-32 和关键块、JPEG 标记与结束符、WebP 文件头和 BMP 文件长度。仅检查文件头无法验证全部像素。装有 Pillow 时可加 `--decode` 对支持的格式进行像素解码。
- **一致性与卡帧检查**：识别零字节、重复帧号、分辨率不一致、通道/Alpha 不一致（如 `RGBA` 混入 `RGB`）、补零位数不统一、体积异常偏小（中位数 10% 以下），以及可选 `--check-duplicates` SHA-256 相邻重复帧检测。
- **离线时间轴报告** 用纯 CSS 同步筛选序列、帧网格和问题明细。`Errors` 包含缺帧，`Missing frames` 单独显示缺帧，`Warnings` 也会显示同时存在错误的警告帧。`All frames` 恢复全部帧，顶部统计始终显示全量结果。单文件 HTML 无脚本、无外链，保留严格 CSP（`default-src 'none'`）和 HTML 转义。
- **退出码** 为 `0` 时表示健康，`1` 表示检出异常，`2` 表示参数或读取错误。

## Module Layout / 目录结构

```text
src/render_sequence_check/
├── __init__.py        # Package version
├── __main__.py        # `python -m render_sequence_check` entrypoint
├── cli.py             # Argparse CLI, examples, UTF-8 stdout, exit codes
├── sequence.py        # Frame pattern discovery (AppleDouble/NFC) & scan entrypoint
├── analysis.py        # Missing-range, size/mode/padding/duplicate/stuck-frame checks
├── inspect_image.py   # ImageInfo model, format dispatch & optional Pillow decode
├── hdr_headers.py     # mmap-friendly OpenEXR & TIFF/BigTIFF binary header parsers
├── raster_headers.py  # Pure-stdlib PNG, JPEG, WebP & BMP structural parsers
├── report.py          # Terminal report (with copy-paste next steps) & offline HTML
└── demo.py            # Synthetic defective PNG sequence generator
```

## Development / 测试

```sh
python -m unittest discover -s tests -v
python -m unittest -v
```

[MIT](LICENSE) © Fcp888
