#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""面向 AI 知识库投喂的 PDF 链接清理工具。

删除 PDF 内嵌的 /Link 交互对象，同时完整保留标准 URL 文字，方便 AI 提取和用户复制。
源文件永不覆盖，页面内容、可见文字、图片和其他类型批注保持不变。
"""

from __future__ import annotations

import argparse
import os
import queue
import sys
import threading
import traceback
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence, Tuple, Union

try:
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject

    PYPDF_IMPORT_ERROR: Optional[BaseException] = None
except BaseException as exc:  # 让 GUI 能显示友好的依赖安装说明
    PdfReader = PdfWriter = None  # type: ignore[assignment]
    ArrayObject = list  # type: ignore[assignment,misc]
    DictionaryObject = dict  # type: ignore[assignment,misc]
    NameObject = str  # type: ignore[assignment,misc]
    PYPDF_IMPORT_ERROR = exc

APP_TITLE = "批量 PDF 去超链接工具（AI 投喂版）"
OUTPUT_SUFFIX = "_无超链接"
INSTALL_HINT = "未找到 pypdf。源码运行请先执行：python -m pip install -U pypdf"


@dataclass(frozen=True)
class ProcessResult:
    source: Path
    status: str  # success / skipped / failed
    message: str
    output: Optional[Path] = None
    removed_links: int = 0


def _configure_console() -> None:
    """尽量让 Windows 控制台正确显示中文。"""
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def _resolve(value: Any) -> Any:
    getter = getattr(value, "get_object", None)
    return getter() if callable(getter) else value


def _as_dictionary(value: Any) -> Optional[Any]:
    try:
        resolved = _resolve(value)
    except Exception:
        return None
    return resolved if hasattr(resolved, "get") else None


def _as_array(value: Any) -> Optional[Any]:
    try:
        resolved = _resolve(value)
    except Exception:
        return None
    if isinstance(resolved, (list, tuple, ArrayObject)):
        return resolved
    return None


def _object_key(value: Any) -> Tuple[Any, ...]:
    """用于遍历 PDF 对象图时防止 /Parent、/Kids 形成循环。"""
    if hasattr(value, "idnum"):
        return (
            "indirect",
            getattr(value, "idnum", None),
            getattr(value, "generation", None),
            id(getattr(value, "pdf", None)),
        )
    try:
        return ("direct", id(_resolve(value)))
    except Exception:
        return ("unresolved", id(value))


def _signature_value_present(value: Any) -> bool:
    signature = _as_dictionary(value)
    if signature is None:
        return False
    # 已签名字段的 /V 通常是包含 /ByteRange、/Contents 的签名字典。
    return any(
        key in signature
        for key in ("/ByteRange", "/Contents", "/Filter", "/SubFilter")
    ) or str(signature.get("/Type", "")) == "/Sig"


def _field_tree_has_signature(
    values: Iterable[Any], inherited_type: Optional[str] = None, seen: Optional[set] = None
) -> bool:
    if seen is None:
        seen = set()
    for raw_value in values:
        key = _object_key(raw_value)
        if key in seen:
            continue
        seen.add(key)
        field = _as_dictionary(raw_value)
        if field is None:
            continue
        field_type = str(field.get("/FT", inherited_type or "")) or inherited_type
        if field_type == "/Sig" and _signature_value_present(field.get("/V")):
            return True
        kids = _as_array(field.get("/Kids"))
        if kids and _field_tree_has_signature(kids, field_type, seen):
            return True
    return False


def _field_or_parent_has_signature(value: Any) -> bool:
    seen = set()
    current = value
    inherited_type: Optional[str] = None
    while current is not None:
        key = _object_key(current)
        if key in seen:
            return False
        seen.add(key)
        field = _as_dictionary(current)
        if field is None:
            return False
        if field.get("/FT") is not None:
            inherited_type = str(field.get("/FT"))
        if inherited_type == "/Sig" and _signature_value_present(field.get("/V")):
            return True
        current = field.get("/Parent")
    return False


def detect_digital_signature(reader: Any) -> Tuple[bool, str]:
    """检测已存在的认证签名或已填写的签名字段。"""
    try:
        root = _as_dictionary(reader.trailer.get("/Root"))
        if root is not None:
            permissions = _as_dictionary(root.get("/Perms"))
            if permissions is not None and permissions.get("/DocMDP") is not None:
                return True, "检测到文档认证签名（/DocMDP）"
            acro_form = _as_dictionary(root.get("/AcroForm"))
            if acro_form is not None:
                fields = _as_array(acro_form.get("/Fields")) or []
                if _field_tree_has_signature(fields):
                    return True, "检测到已填写的数字签名字段"

        # 兼容未正确挂接在 /AcroForm/Fields 中的签名控件。
        for page in reader.pages:
            annotations = _as_array(page.get("/Annots")) or []
            for annotation_ref in annotations:
                annotation = _as_dictionary(annotation_ref)
                if annotation is None:
                    continue
                if str(annotation.get("/Subtype", "")) == "/Widget":
                    if _field_or_parent_has_signature(annotation_ref):
                        return True, "检测到页面上的数字签名控件"
    except Exception as exc:
        # 签名检测失败时宁可跳过，避免误使签名失效。
        return True, "无法可靠检查数字签名：{}".format(exc)
    return False, "未检测到数字签名"


def annotation_profile(reader: Any) -> Tuple[Counter, ...]:
    """返回每页除 /Link 外的注释类型计数，供写出后复核。"""
    profiles = []
    for page in reader.pages:
        counter: Counter = Counter()
        annotations = _as_array(page.get("/Annots")) or []
        for annotation_ref in annotations:
            annotation = _as_dictionary(annotation_ref)
            subtype = str(annotation.get("/Subtype", "<未知>")) if annotation else "<未知>"
            if subtype != "/Link":
                counter[subtype] += 1
        profiles.append(counter)
    return tuple(profiles)


def count_link_annotations(reader: Any) -> int:
    count = 0
    for page in reader.pages:
        annotations = _as_array(page.get("/Annots")) or []
        for annotation_ref in annotations:
            annotation = _as_dictionary(annotation_ref)
            if annotation is not None and str(annotation.get("/Subtype", "")) == "/Link":
                count += 1
    return count


def extract_all_text(reader: Any) -> Tuple[str, ...]:
    texts = []
    for page_number, page in enumerate(reader.pages, start=1):
        try:
            texts.append(page.extract_text() or "")
        except Exception as exc:
            raise RuntimeError("第 {} 页文字提取失败，无法完成一致性校验：{}".format(page_number, exc)) from exc
    return tuple(texts)


def remove_link_annotations_in_memory(reader: Any) -> int:
    """只修改 reader 的内存对象，不改源文件。返回删除数量。"""
    removed = 0
    annots_key = NameObject("/Annots")
    for page in reader.pages:
        annotations = _as_array(page.get("/Annots"))
        if annotations is None:
            continue
        kept = ArrayObject()
        for annotation_ref in annotations:
            annotation = _as_dictionary(annotation_ref)
            if annotation is not None and str(annotation.get("/Subtype", "")) == "/Link":
                removed += 1
            else:
                kept.append(annotation_ref)
        if kept:
            page[annots_key] = kept
        else:
            page.pop(annots_key, None)
    return removed


def prune_unreferenced_objects(writer: Any) -> None:
    """移除因删除注释引用而变成孤立的 PDF 对象。"""
    compact = getattr(writer, "compress_identical_objects", None)
    if not callable(compact):
        return
    try:
        # pypdf 5/6 的参数名。关闭去重，只清理不可达对象。
        compact(remove_duplicates=False, remove_unreferenced=True)
    except TypeError:
        # 兼容较早版本 pypdf 的参数名。
        compact(remove_identicals=False, remove_orphans=True)


def unique_output_path(source: Path) -> Path:
    base = source.with_name(source.stem + OUTPUT_SUFFIX + ".pdf")
    if not base.exists():
        return base
    index = 2
    while True:
        candidate = source.with_name("{}{}_{}.pdf".format(source.stem, OUTPUT_SUFFIX, index))
        if not candidate.exists():
            return candidate
        index += 1


def _delete_new_output(path: Optional[Path]) -> None:
    if path is None:
        return
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


def process_pdf(
    source_value: Union[os.PathLike, str], allow_signed: bool = False
) -> ProcessResult:
    source = Path(source_value).expanduser()
    if PYPDF_IMPORT_ERROR is not None:
        return ProcessResult(source, "failed", INSTALL_HINT)
    if not source.exists():
        return ProcessResult(source, "failed", "文件不存在")
    if not source.is_file():
        return ProcessResult(source, "failed", "不是文件")
    if source.suffix.lower() != ".pdf":
        return ProcessResult(source, "failed", "不是 PDF 文件")

    output: Optional[Path] = None
    output_created = False
    try:
        with source.open("rb") as source_stream:
            reader = PdfReader(source_stream, strict=False)
            if reader.is_encrypted:
                return ProcessResult(
                    source,
                    "skipped",
                    "检测到加密 PDF。为避免密码和权限问题，未处理",
                )

            is_signed, signature_reason = detect_digital_signature(reader)
            if is_signed and not allow_signed:
                return ProcessResult(
                    source,
                    "skipped",
                    signature_reason + "；默认跳过，以免数字签名失效",
                )

            source_page_count = len(reader.pages)
            source_text = extract_all_text(reader)
            source_other_annotations = annotation_profile(reader)
            links_before = count_link_annotations(reader)

            # 先完整克隆文档，再在 writer 的页面树中移除链接；这样既保留目录、
            # 表单和元数据，也确保修改作用于最终写出的页面对象。
            writer = PdfWriter()
            writer.clone_document_from_reader(reader)
            removed = remove_link_annotations_in_memory(writer)
            if removed != links_before:
                raise RuntimeError(
                    "删除数量异常：处理前检测到 {} 个链接，实际删除 {} 个".format(
                        links_before, removed
                    )
                )
            prune_unreferenced_objects(writer)
            output = unique_output_path(source)
            # x 模式确保即使遇到并发或重名，也绝不覆盖已有文件。
            with output.open("xb") as output_stream:
                output_created = True
                writer.write(output_stream)

        # 关闭输入文件后，重新打开成品做独立验证。
        with output.open("rb") as output_stream:
            verification_reader = PdfReader(output_stream, strict=False)
            if verification_reader.is_encrypted:
                raise RuntimeError("输出文件意外变成加密状态")
            links_after = count_link_annotations(verification_reader)
            output_page_count = len(verification_reader.pages)
            output_text = extract_all_text(verification_reader)
            output_other_annotations = annotation_profile(verification_reader)
        raw_output = output.read_bytes()

        errors = []
        if links_after != 0:
            errors.append("仍有 {} 个 /Link 注释".format(links_after))
        if output_page_count != source_page_count:
            errors.append("页数不一致（原 {}，输出 {}）".format(source_page_count, output_page_count))
        if output_text != source_text:
            different_pages = [
                str(index)
                for index, (before, after) in enumerate(zip(source_text, output_text), start=1)
                if before != after
            ]
            errors.append(
                "提取文字不一致{}".format(
                    "（第 {} 页）".format("、".join(different_pages)) if different_pages else ""
                )
            )
        if output_other_annotations != source_other_annotations:
            errors.append("其他类型注释的数量或类型不一致")
        if (
            b"/Subtype /Link" in raw_output
            or b"/Subtype/Link" in raw_output
            or b"/URI" in raw_output
        ):
            errors.append("PDF 原始对象中仍有链接或 URI 动作")
        if errors:
            raise RuntimeError("写出后校验失败：" + "；".join(errors))

        warning = "；注意：原数字签名已失效" if is_signed else ""
        return ProcessResult(
            source,
            "success",
            "已删除 {} 个内嵌链接；校验通过：/Link=0、/URI=0、页数={}、URL 文字及其他内容一致{}".format(
                removed, source_page_count, warning
            ),
            output=output,
            removed_links=removed,
        )
    except FileExistsError:
        # 极少见的并发重名；重新分配一次名称再让用户重试，比覆盖安全。
        return ProcessResult(source, "failed", "输出文件名刚被占用，请重试")
    except Exception as exc:
        if output_created:
            _delete_new_output(output)
        return ProcessResult(source, "failed", "{}".format(exc))


def format_result(result: ProcessResult) -> str:
    labels = {"success": "成功", "skipped": "跳过", "failed": "失败"}
    lines = ["[{}] {}".format(labels.get(result.status, result.status), result.source)]
    lines.append("  " + result.message)
    if result.output is not None:
        lines.append("  输出：{}".format(result.output))
    return "\n".join(lines)


def process_many(paths: Sequence[str], allow_signed: bool = False) -> Sequence[ProcessResult]:
    return [process_pdf(path, allow_signed=allow_signed) for path in paths]


class ChineseArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.print_usage(sys.stderr)
        self.exit(2, "参数错误：{}\n".format(message))


def build_parser() -> argparse.ArgumentParser:
    parser = ChineseArgumentParser(
        description="删除 PDF 内嵌 /Link 对象，完整保留供 AI 提取和用户复制的网址文字。",
        add_help=False,
    )
    parser.add_argument("pdf", nargs="*", help="一个或多个 PDF 文件路径")
    parser.add_argument(
        "--允许签名失效",
        "--allow-signed",
        action="store_true",
        dest="allow_signed",
        help="仍处理已签名 PDF（重写 PDF 会使原签名失效）",
    )
    parser.add_argument("--gui", action="store_true", help="打开图形界面")
    parser.add_argument("-h", "--help", action="help", help="显示本帮助")
    return parser


def launch_gui(default_allow_signed: bool = False) -> int:
    try:
        import tkinter as tk
        from tkinter import filedialog, messagebox, ttk
    except ImportError as exc:
        print("无法打开图形界面：{}".format(exc), file=sys.stderr)
        return 2

    root = tk.Tk()
    root.title(APP_TITLE)
    root.geometry("780x520")
    root.minsize(660, 420)

    container = ttk.Frame(root, padding=14)
    container.pack(fill="both", expand=True)
    ttk.Label(
        container,
        text="AI 投喂模式：删除 PDF 内嵌超链接对象，完整保留标准网址文字。WPS 可能自动识别文字，但 PDF 内部已无链接对象。原文件不会被覆盖。",
        wraplength=730,
        justify="left",
    ).pack(anchor="w", pady=(0, 10))

    allow_signed_var = tk.BooleanVar(value=default_allow_signed)
    allow_signed_check = ttk.Checkbutton(
        container,
        text="仍处理已签名 PDF（会使原数字签名失效）",
        variable=allow_signed_var,
    )
    allow_signed_check.pack(anchor="w", pady=(0, 10))

    controls = ttk.Frame(container)
    controls.pack(fill="x", pady=(0, 10))
    choose_button = ttk.Button(controls, text="选择 PDF 并开始处理")
    choose_button.pack(side="left")
    status_var = tk.StringVar(value="请选择一个或多个 PDF 文件。")
    ttk.Label(controls, textvariable=status_var).pack(side="left", padx=(12, 0))

    report_frame = ttk.Frame(container)
    report_frame.pack(fill="both", expand=True)
    report = tk.Text(report_frame, wrap="word", state="disabled", font=("Microsoft YaHei UI", 10))
    scrollbar = ttk.Scrollbar(report_frame, orient="vertical", command=report.yview)
    report.configure(yscrollcommand=scrollbar.set)
    report.pack(side="left", fill="both", expand=True)
    scrollbar.pack(side="right", fill="y")

    event_queue: queue.Queue = queue.Queue()
    running = {"active": False}

    def append_report(text_value: str) -> None:
        report.configure(state="normal")
        report.insert("end", text_value + "\n\n")
        report.see("end")
        report.configure(state="disabled")

    def poll_events() -> None:
        try:
            while True:
                event, payload = event_queue.get_nowait()
                if event == "result":
                    append_report(format_result(payload))
                elif event == "done":
                    running["active"] = False
                    choose_button.configure(state="normal")
                    allow_signed_check.configure(state="normal")
                    success_count, skipped_count, failed_count = payload
                    status_var.set(
                        "完成：成功 {}，跳过 {}，失败 {}。".format(
                            success_count, skipped_count, failed_count
                        )
                    )
                    messagebox.showinfo(APP_TITLE, status_var.get())
        except queue.Empty:
            pass
        root.after(100, poll_events)

    def worker(selected_paths: Tuple[str, ...], allow_signed: bool) -> None:
        counts = Counter()
        for selected_path in selected_paths:
            result = process_pdf(selected_path, allow_signed=allow_signed)
            counts[result.status] += 1
            event_queue.put(("result", result))
        event_queue.put(
            (
                "done",
                (counts["success"], counts["skipped"], counts["failed"]),
            )
        )

    def choose_files() -> None:
        if running["active"]:
            return
        selected = filedialog.askopenfilenames(
            parent=root,
            title="选择要去除超链接的 PDF",
            filetypes=(("PDF 文件", "*.pdf"), ("所有文件", "*.*")),
        )
        if not selected:
            return
        if PYPDF_IMPORT_ERROR is not None:
            append_report("[失败] " + INSTALL_HINT)
            messagebox.showerror(APP_TITLE, INSTALL_HINT)
            return
        running["active"] = True
        choose_button.configure(state="disabled")
        allow_signed_check.configure(state="disabled")
        status_var.set("正在处理 {} 个文件……".format(len(selected)))
        thread = threading.Thread(
            target=worker,
            args=(tuple(selected), bool(allow_signed_var.get())),
            daemon=True,
        )
        thread.start()

    choose_button.configure(command=choose_files)
    root.after(100, poll_events)
    root.mainloop()
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    _configure_console()
    parser = build_parser()
    arguments = parser.parse_args(argv)
    if arguments.gui or not arguments.pdf:
        return launch_gui(default_allow_signed=arguments.allow_signed)
    if PYPDF_IMPORT_ERROR is not None:
        print(INSTALL_HINT, file=sys.stderr)
        return 2

    results = process_many(arguments.pdf, allow_signed=arguments.allow_signed)
    for index, result in enumerate(results):
        if index:
            print()
        print(format_result(result))
    success_count = sum(result.status == "success" for result in results)
    skipped_count = sum(result.status == "skipped" for result in results)
    failed_count = sum(result.status == "failed" for result in results)
    print(
        "\n汇总：成功 {}，跳过 {}，失败 {}。".format(
            success_count, skipped_count, failed_count
        )
    )
    exit_code = 0 if skipped_count == 0 and failed_count == 0 else 1
    # A console-packaged EXE stays open after drag-and-drop so the user can
    # read the per-file report. Normal Python/terminal use remains non-blocking.
    if getattr(sys, "frozen", False):
        try:
            input("\n处理完成，按 Enter 键关闭窗口……")
        except (EOFError, OSError):
            pass
    return exit_code


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\n操作已取消。", file=sys.stderr)
        raise SystemExit(130)
    except Exception:
        print("发生未处理错误：", file=sys.stderr)
        traceback.print_exc()
        raise SystemExit(2)
