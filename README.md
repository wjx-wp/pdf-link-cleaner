# PDF Link Cleaner

Remove embedded `/Link` annotations from PDFs while keeping the visible URL text unchanged. This is useful when preparing documents for ITSM systems, AI Q&A, RAG, or knowledge-base ingestion: the AI can still extract and return the original URL, but the PDF itself no longer contains clickable link annotations.

## Features

- Batch-select PDFs in a desktop GUI, or pass multiple paths on the command line.
- Removes only `/Subtype /Link` annotations.
- Preserves visible URL text, page count, extracted text, images, layout, and other annotation types.
- Never overwrites the source file; outputs `*_无超链接.pdf` with automatic collision-safe numbering.
- Skips encrypted PDFs and signed PDFs by default.
- Reopens every output and verifies `/Link=0`, `/URI=0`, matching page count, matching extracted text, and matching non-link annotations.
- Windows and macOS binaries are built from the same Python source.

> **Viewer auto-detection:** WPS, browsers, Preview, or other PDF viewers may detect plain `https://...` text and make it clickable locally. That behavior is created by the viewer and does not mean the PDF still contains a `/Link` annotation.

## Downloads

Use the assets on the latest GitHub Release:

- `PDF-Link-Cleaner-Windows-x64.exe`
- `PDF-Link-Cleaner-macOS-arm64.zip` for Apple Silicon Macs
- `PDF-Link-Cleaner-macOS-x64.zip` for Intel Macs

The macOS app is ad-hoc signed, not Apple-notarized. On first launch, right-click the app and choose **Open** if Gatekeeper displays a warning.

## Run from source

```bash
python -m pip install -e .
pdf-link-cleaner
```

With file paths:

```bash
pdf-link-cleaner "document 1.pdf" "document 2.pdf"
```

## Build locally

macOS:

```bash
chmod +x scripts/build_macos.sh
./scripts/build_macos.sh
```

Windows:

```powershell
python -m pip install -e . pyinstaller
python -m PyInstaller --noconfirm --clean --onefile --console --name "PDF-Link-Cleaner-Windows-x64" src/pdf_link_cleaner.py
```

## 中文说明

这个工具面向 ITSM、AI 问答、RAG 和知识库投喂场景：它只删除 PDF 内嵌的 `/Link` 超链接对象，完整保留页面上的标准 URL 文字，方便 AI 提取并在回答中返回，用户也可以复制到浏览器。

WPS 等阅读器可能自动识别普通网址文字并临时显示为可点击，这是阅读器行为，不代表 PDF 内仍有 `/Link`。工具会重新打开成品，验证 `/Link=0`、`/URI=0`、页数与逐页文字一致，并保留其他类型批注。

## Privacy

Processing is local. The application does not upload PDFs or document contents.

## License

MIT
