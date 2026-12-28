import os
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk
import easyocr
import numpy as np
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener
from tkinterdnd2 import DND_FILES, TkinterDnD

# 註冊 HEIC 支援
register_heif_opener()

# 支援的圖片副檔名
SUPPORTED_EXTS = {".heic", ".heif", ".png", ".jpg", ".jpeg", ".webp"}

# 莫蘭迪藍灰配色
COLORS = {
    "bg": "#E8ECEF",          # 整體底色（淺霧灰）
    "card": "#F5F7F8",        # 卡片背景（暖灰白）
    "border": "#C7D0D6",      # 邊框線（霧藍灰）
    "primary": "#6C8292",     # 主按鈕（莫蘭迪藍灰）
    "primary_hover": "#586D7C",
    "start": "#7A9A8B",       # 開始輸出（鼠尾草綠）
    "start_hover": "#658375",
    "pause": "#C9A66B",       # 暫停（莫蘭迪芥黃）
    "pause_hover": "#B59258",
    "stop": "#B87A7A",        # 停止/取消（莫蘭迪磚紅）
    "stop_hover": "#A36666",
    "text": "#3A444C",        # 主要文字（深鐵灰）
    "text_muted": "#6E7B85",  # 次要文字
    "drop_bg": "#DCE3E8",     # 拖曳區底色
}

FONT_FAMILY = "Microsoft JhengHei" if sys.platform == "win32" else "PingFang TC"

# 格式：顯示名稱 -> (EasyOCR 語言包清單, allowlist 字元限制, 清單簡稱)
LANG_OPTIONS = {
    "繁體中文（含英數）": (["ch_tra", "en"], None, "繁中"),
    "英文 / 數字": (["en"], None, "英數"),
    "純數字模式": (["en"], "0123456789.,-+:/%$() ", "純數字"),
    "日文（含英數）": (["ja", "en"], None, "日文"),
    "韓文（含英數）": (["ko", "en"], None, "韓文"),
}


class DnDCTk(ctk.CTk, TkinterDnD.DnDWrapper):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.TkdndVersion = TkinterDnD._require(self)


class ImageOCRApp(DnDCTk):
    def __init__(self):
        super().__init__()

        self.title("圖片轉文字工具 - 多語系 OCR Batch Tool")
        self.geometry("1160x740")
        self.minsize(980, 640)
        ctk.set_appearance_mode("light")
        self.configure(fg_color=COLORS["bg"])

        # 資料結構：list of dict
        # {path, orig_name, out_name, ext, size_str, dims, text, target_lang, done_lang}
        self.items = []
        self.selected_idx = None
        self.readers = {}  # 快取模型：cache_key -> easyocr.Reader

        # 執行緒控制
        self.worker_thread = None
        self.pause_event = threading.Event()
        self.pause_event.set()
        self.stop_event = threading.Event()
        self.is_running = False

        # UI 變數
        self.default_lang_var = ctk.StringVar(value="繁體中文（含英數）")
        self.item_lang_var = ctk.StringVar(value="繁體中文（含英數）")
        self.rename_mode_var = ctk.StringVar(value="single")  # single / batch
        self.rename_entry_var = ctk.StringVar()
        self.out_mode_var = ctk.StringVar(value="source")     # source / custom
        self.custom_out_dir = ctk.StringVar(value="")
        self.copy_img_var = ctk.BooleanVar(value=False)

        self._build_ui()

    def _build_ui(self):
        # 頂部標題列
        header = ctk.CTkFrame(
            self, fg_color=COLORS["card"], corner_radius=12,
            border_width=1, border_color=COLORS["border"]
        )
        header.pack(fill="x", padx=16, pady=(14, 8))

        ctk.CTkLabel(
            header, text="圖片轉文字工具 (HEIC / PNG / JPG / WebP → TXT)",
            font=(FONT_FAMILY, 16, "bold"), text_color=COLORS["text"]
        ).pack(side="left", padx=16, pady=12)

        lang_frame = ctk.CTkFrame(header, fg_color="transparent")
        lang_frame.pack(side="right", padx=16, pady=8)
        ctk.CTkLabel(
            lang_frame, text="預設語言：",
            font=(FONT_FAMILY, 12), text_color=COLORS["text"]
        ).pack(side="left", padx=(0, 6))
        ctk.CTkOptionMenu(
            lang_frame, variable=self.default_lang_var, values=list(LANG_OPTIONS.keys()),
            fg_color=COLORS["primary"], button_color=COLORS["primary_hover"],
            font=(FONT_FAMILY, 12), width=165
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            lang_frame, text="套用至全部", width=90,
            fg_color=COLORS["text_muted"], hover_color=COLORS["text"],
            font=(FONT_FAMILY, 12), command=self._apply_lang_to_all
        ).pack(side="left")

        # 中間主區域（左右分欄）
        main_pane = ctk.CTkFrame(self, fg_color="transparent")
        main_pane.pack(fill="both", expand=True, padx=16, pady=4)
        main_pane.grid_columnconfigure(0, weight=5)
        main_pane.grid_columnconfigure(1, weight=6)
        main_pane.grid_rowconfigure(0, weight=1)

        # --- 左側：拖曳區 + 檔案清單 + 檔名修改 ---
        left_card = ctk.CTkFrame(
            main_pane, fg_color=COLORS["card"], corner_radius=12,
            border_width=1, border_color=COLORS["border"]
        )
        left_card.grid(row=0, column=0, sticky="nsew", padx=(0, 8), pady=0)

        # 拖曳區
        self.drop_frame = ctk.CTkFrame(
            left_card, fg_color=COLORS["drop_bg"], corner_radius=10,
            border_width=2, border_color=COLORS["border"], height=88
        )
        self.drop_frame.pack(fill="x", padx=12, pady=12)
        self.drop_frame.pack_propagate(False)

        drop_label = ctk.CTkLabel(
            self.drop_frame,
            text="將圖片檔案拖曳到此處\n支援 HEIC / PNG / JPG / WebP（可多選或拖入資料夾）",
            font=(FONT_FAMILY, 13), text_color=COLORS["text"]
        )
        drop_label.pack(expand=True)

        for widget in (self.drop_frame, drop_label):
            widget.drop_target_register(DND_FILES)
            widget.dnd_bind("<<Drop>>", self._on_drop)

        btn_row = ctk.CTkFrame(left_card, fg_color="transparent")
        btn_row.pack(fill="x", padx=12, pady=(0, 8))
        ctk.CTkButton(
            btn_row, text="加入圖片", width=90,
            fg_color=COLORS["primary"], hover_color=COLORS["primary_hover"],
            font=(FONT_FAMILY, 12), command=self._browse_files
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            btn_row, text="移除選取", width=90,
            fg_color=COLORS["text_muted"], hover_color=COLORS["text"],
            font=(FONT_FAMILY, 12), command=self._remove_selected
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            btn_row, text="清空清單", width=90,
            fg_color=COLORS["stop"], hover_color=COLORS["stop_hover"],
            font=(FONT_FAMILY, 12), command=self._clear_all
        ).pack(side="left")

        # 檔案清單 (Listbox)
        list_frame = ctk.CTkFrame(
            left_card, fg_color="#FFFFFF", corner_radius=8,
            border_width=1, border_color=COLORS["border"]
        )
        list_frame.pack(fill="both", expand=True, padx=12, pady=(0, 10))

        self.file_listbox = tk.Listbox(
            list_frame, font=(FONT_FAMILY, 11), bg="#FFFFFF", fg=COLORS["text"],
            selectbackground=COLORS["primary"], selectforeground="#FFFFFF",
            relief="flat", highlightthickness=0, activestyle="none"
        )
        scrollbar = ctk.CTkScrollbar(list_frame, command=self.file_listbox.yview)
        self.file_listbox.configure(yscrollcommand=scrollbar.set)
        self.file_listbox.pack(side="left", fill="both", expand=True, padx=4, pady=4)
        scrollbar.pack(side="right", fill="y", padx=(0, 2), pady=4)
        self.file_listbox.bind("<<ListboxSelect>>", self._on_select_item)

        # 檔名修改區
        rename_box = ctk.CTkFrame(left_card, fg_color=COLORS["bg"], corner_radius=8)
        rename_box.pack(fill="x", padx=12, pady=(0, 12))

        ctk.CTkLabel(
            rename_box, text="修改輸出檔名（不含副檔名）",
            font=(FONT_FAMILY, 12, "bold"), text_color=COLORS["text"]
        ).pack(anchor="w", padx=10, pady=(8, 4))

        mode_row = ctk.CTkFrame(rename_box, fg_color="transparent")
        mode_row.pack(fill="x", padx=10, pady=(0, 6))
        ctk.CTkRadioButton(
            mode_row, text="單一修改（僅目前選取）", variable=self.rename_mode_var,
            value="single", font=(FONT_FAMILY, 12), text_color=COLORS["text"],
            fg_color=COLORS["primary"]
        ).pack(side="left", padx=(0, 14))
        ctk.CTkRadioButton(
            mode_row, text="整批修改（前綴+01, 02...）", variable=self.rename_mode_var,
            value="batch", font=(FONT_FAMILY, 12), text_color=COLORS["text"],
            fg_color=COLORS["primary"]
        ).pack(side="left")

        entry_row = ctk.CTkFrame(rename_box, fg_color="transparent")
        entry_row.pack(fill="x", padx=10, pady=(0, 10))
        ctk.CTkEntry(
            entry_row, textvariable=self.rename_entry_var,
            placeholder_text="例如：總資料", font=(FONT_FAMILY, 12)
        ).pack(side="left", fill="x", expand=True, padx=(0, 8))
        ctk.CTkButton(
            entry_row, text="套用檔名", width=85,
            fg_color=COLORS["primary"], hover_color=COLORS["primary_hover"],
            font=(FONT_FAMILY, 12), command=self._apply_rename
        ).pack(side="right")

        # --- 右側：素材資訊 + 縮圖預覽 + 個別語言 + 原始文字 ---
        right_card = ctk.CTkFrame(
            main_pane, fg_color=COLORS["card"], corner_radius=12,
            border_width=1, border_color=COLORS["border"]
        )
        right_card.grid(row=0, column=1, sticky="nsew", padx=(8, 0), pady=0)

        ctk.CTkLabel(
            right_card, text="原始素材內容與文字預覽",
            font=(FONT_FAMILY, 14, "bold"), text_color=COLORS["text"]
        ).pack(anchor="w", padx=14, pady=(12, 6))

        preview_top = ctk.CTkFrame(right_card, fg_color=COLORS["bg"], corner_radius=8)
        preview_top.pack(fill="x", padx=14, pady=(0, 8))

        self.thumb_label = ctk.CTkLabel(
            preview_top, text="尚未選取圖片", width=180, height=140,
            fg_color="#FFFFFF", corner_radius=6, text_color=COLORS["text_muted"]
        )
        self.thumb_label.pack(side="left", padx=10, pady=10)

        self.meta_label = ctk.CTkLabel(
            preview_top,
            text="檔案名稱：-\n輸出檔名：-\n格式 / 尺寸：-\n檔案大小：-\n原始路徑：-",
            font=(FONT_FAMILY, 12), text_color=COLORS["text"], justify="left", anchor="w"
        )
        self.meta_label.pack(side="left", fill="both", expand=True, padx=(4, 10), pady=10)

        # 個別圖片語言切換列
        item_lang_row = ctk.CTkFrame(right_card, fg_color=COLORS["bg"], corner_radius=8)
        item_lang_row.pack(fill="x", padx=14, pady=(0, 8))

        ctk.CTkLabel(
            item_lang_row, text="此張辨識語言：",
            font=(FONT_FAMILY, 12, "bold"), text_color=COLORS["text"]
        ).pack(side="left", padx=(10, 6), pady=8)

        self.item_lang_menu = ctk.CTkOptionMenu(
            item_lang_row, variable=self.item_lang_var, values=list(LANG_OPTIONS.keys()),
            fg_color=COLORS["primary"], button_color=COLORS["primary_hover"],
            font=(FONT_FAMILY, 12), width=170, command=self._on_item_lang_changed
        )
        self.item_lang_menu.pack(side="left", padx=(0, 8), pady=8)

        ctk.CTkButton(
            item_lang_row, text="立即辨識此張", width=105, height=28,
            fg_color=COLORS["primary"], hover_color=COLORS["primary_hover"],
            font=(FONT_FAMILY, 12), command=self._preview_ocr_current
        ).pack(side="right", padx=10, pady=8)

        # 原始文字區
        ctk.CTkLabel(
            right_card, text="辨識出的原始文字（可直接編輯微調）：",
            font=(FONT_FAMILY, 12, "bold"), text_color=COLORS["text"]
        ).pack(anchor="w", padx=14, pady=(0, 4))

        self.text_box = ctk.CTkTextbox(
            right_card, font=(FONT_FAMILY, 13), fg_color="#FFFFFF",
            text_color=COLORS["text"], border_width=1,
            border_color=COLORS["border"], corner_radius=8
        )
        self.text_box.pack(fill="both", expand=True, padx=14, pady=(0, 12))
        self.text_box.bind("<KeyRelease>", self._on_text_edited)

        # --- 底部：輸出設定與控制按鈕 ---
        bottom_card = ctk.CTkFrame(
            self, fg_color=COLORS["card"], corner_radius=12,
            border_width=1, border_color=COLORS["border"]
        )
        bottom_card.pack(fill="x", padx=16, pady=(8, 14))

        out_row = ctk.CTkFrame(bottom_card, fg_color="transparent")
        out_row.pack(fill="x", padx=14, pady=(10, 6))

        ctk.CTkRadioButton(
            out_row, text="在原始資料夾建立 OK 資料夾", variable=self.out_mode_var,
            value="source", font=(FONT_FAMILY, 12), text_color=COLORS["text"],
            fg_color=COLORS["primary"]
        ).pack(side="left", padx=(0, 16))
        ctk.CTkRadioButton(
            out_row, text="自訂輸出位置（自動建立 OK）", variable=self.out_mode_var,
            value="custom", font=(FONT_FAMILY, 12), text_color=COLORS["text"],
            fg_color=COLORS["primary"]
        ).pack(side="left", padx=(0, 8))
        ctk.CTkEntry(
            out_row, textvariable=self.custom_out_dir,
            placeholder_text="選擇輸出資料夾...", font=(FONT_FAMILY, 12), width=250
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            out_row, text="瀏覽", width=65,
            fg_color=COLORS["primary"], hover_color=COLORS["primary_hover"],
            font=(FONT_FAMILY, 12), command=self._choose_output_dir
        ).pack(side="left", padx=(0, 12))
        ctk.CTkCheckBox(
            out_row, text="同時複製原圖至 OK", variable=self.copy_img_var,
            font=(FONT_FAMILY, 12), text_color=COLORS["text"], fg_color=COLORS["primary"]
        ).pack(side="left")

        ctrl_row = ctk.CTkFrame(bottom_card, fg_color="transparent")
        ctrl_row.pack(fill="x", padx=14, pady=(4, 12))

        self.progress = ctk.CTkProgressBar(ctrl_row, progress_color=COLORS["start"], height=12)
        self.progress.pack(side="left", fill="x", expand=True, padx=(0, 12))
        self.progress.set(0)

        self.status_label = ctk.CTkLabel(
            ctrl_row, text="待命中", font=(FONT_FAMILY, 12),
            text_color=COLORS["text_muted"], width=220, anchor="e"
        )
        self.status_label.pack(side="left", padx=(0, 12))

        self.btn_start = ctk.CTkButton(
            ctrl_row, text="開始輸出", width=95,
            fg_color=COLORS["start"], hover_color=COLORS["start_hover"],
            font=(FONT_FAMILY, 13, "bold"), command=self._start_export
        )
        self.btn_start.pack(side="left", padx=4)

        self.btn_pause = ctk.CTkButton(
            ctrl_row, text="暫停", width=80,
            fg_color=COLORS["pause"], hover_color=COLORS["pause_hover"],
            font=(FONT_FAMILY, 13, "bold"), state="disabled", command=self._toggle_pause
        )
        self.btn_pause.pack(side="left", padx=4)

        self.btn_stop = ctk.CTkButton(
            ctrl_row, text="停止/取消", width=95,
            fg_color=COLORS["stop"], hover_color=COLORS["stop_hover"],
            font=(FONT_FAMILY, 13, "bold"), state="disabled", command=self._stop_export
        )
        self.btn_stop.pack(side="left", padx=4)

    # ---------- 語言設定 ----------
    def _on_item_lang_changed(self, new_lang):
        if self.selected_idx is not None and self.selected_idx < len(self.items):
            self.items[self.selected_idx]["target_lang"] = new_lang
            self._refresh_listbox()
            self.status_label.configure(text=f"已將此張語言設為：{new_lang}")

    def _apply_lang_to_all(self):
        if not self.items:
            return
        lang = self.default_lang_var.get()
        for item in self.items:
            item["target_lang"] = lang
        if self.selected_idx is not None:
            self.item_lang_var.set(lang)
        self._refresh_listbox()
        self.status_label.configure(text=f"已將全部 {len(self.items)} 張設為：{lang}")

    # ---------- 檔案載入與清單 ----------
    def _on_drop(self, event):
        paths = self.tk.splitlist(event.data)
        self._add_paths(paths)

    def _browse_files(self):
        paths = filedialog.askopenfilenames(
            title="選擇圖片檔案",
            filetypes=[("圖片檔案", "*.heic *.heif *.png *.jpg *.jpeg *.webp"), ("所有檔案", "*.*")]
        )
        if paths:
            self._add_paths(paths)

    def _add_paths(self, paths):
        existing = {item["path"] for item in self.items}
        added = 0
        for p in paths:
            path = Path(p)
            if path.is_dir():
                for child in sorted(path.iterdir()):
                    if child.suffix.lower() in SUPPORTED_EXTS and str(child) not in existing:
                        self._append_item(child)
                        existing.add(str(child))
                        added += 1
            elif path.is_file() and path.suffix.lower() in SUPPORTED_EXTS and str(path) not in existing:
                self._append_item(path)
                existing.add(str(path))
                added += 1

        if added:
            self._refresh_listbox()
            if self.selected_idx is None:
                self.file_listbox.selection_set(0)
                self._on_select_item()
            self.status_label.configure(text=f"已加入 {added} 個檔案（共 {len(self.items)} 個）")

    def _append_item(self, path: Path):
        size_kb = path.stat().st_size / 1024
        size_str = f"{size_kb / 1024:.2f} MB" if size_kb >= 1024 else f"{size_kb:.1f} KB"
        dims = "-"
        try:
            with Image.open(path) as img:
                dims = f"{img.width} x {img.height} px"
        except Exception:
            pass

        self.items.append({
            "path": str(path),
            "orig_name": path.stem,
            "out_name": path.stem,
            "ext": path.suffix.upper().lstrip("."),
            "size_str": size_str,
            "dims": dims,
            "text": None,
            "target_lang": self.default_lang_var.get(),
            "done_lang": None,
        })

    def _refresh_listbox(self):
        sel = self.selected_idx
        self.file_listbox.delete(0, tk.END)
        for i, item in enumerate(self.items, start=1):
            mark = "✓" if (item["text"] is not None and item["done_lang"] == item["target_lang"]) else " "
            short_lang = LANG_OPTIONS[item["target_lang"]][2]
            self.file_listbox.insert(
                tk.END,
                f"{mark} {i:02d}. [{short_lang}] {item['orig_name']}.{item['ext'].lower()}  →  {item['out_name']}.txt"
            )
        if sel is not None and 0 <= sel < len(self.items):
            self.file_listbox.selection_set(sel)

    def _on_select_item(self, event=None):
        sel = self.file_listbox.curselection()
        if not sel:
            return
        idx = sel[0]
        self.selected_idx = idx
        item = self.items[idx]
        self.rename_entry_var.set(item["out_name"])
        self.item_lang_var.set(item["target_lang"])

        self.meta_label.configure(
            text=(
                f"檔案名稱：{item['orig_name']}.{item['ext'].lower()}\n"
                f"輸出檔名：{item['out_name']}.txt\n"
                f"格式 / 尺寸：{item['ext']} / {item['dims']}\n"
                f"檔案大小：{item['size_str']}\n"
                f"原始路徑：{Path(item['path']).parent}"
            )
        )

        # 更新縮圖
        try:
            with Image.open(item["path"]) as img:
                img = ImageOps.exif_transpose(img).convert("RGB")
                img.thumbnail((170, 130))
                ctk_img = ctk.CTkImage(light_image=img, size=img.size)
                self.thumb_label.configure(image=ctk_img, text="")
                self.thumb_label.image = ctk_img
        except Exception:
            self.thumb_label.configure(image=None, text="無法預覽")

        # 更新文字框
        self.text_box.delete("1.0", tk.END)
        if item["text"] is not None:
            self.text_box.insert("1.0", item["text"])

    def _on_text_edited(self, event=None):
        if self.selected_idx is not None and self.selected_idx < len(self.items):
            self.items[self.selected_idx]["text"] = self.text_box.get("1.0", "end-1c")

    def _remove_selected(self):
        if self.selected_idx is None:
            return
        self.items.pop(self.selected_idx)
        self.selected_idx = None
        self._refresh_listbox()
        self.text_box.delete("1.0", tk.END)
        self.thumb_label.configure(image=None, text="尚未選取圖片")
        self.meta_label.configure(text="檔案名稱：-\n輸出檔名：-\n格式 / 尺寸：-\n檔案大小：-\n原始路徑：-")

    def _clear_all(self):
        self.items.clear()
        self.selected_idx = None
        self._refresh_listbox()
        self.text_box.delete("1.0", tk.END)
        self.thumb_label.configure(image=None, text="尚未選取圖片")
        self.meta_label.configure(text="檔案名稱：-\n輸出檔名：-\n格式 / 尺寸：-\n檔案大小：-\n原始路徑：-")
        self.progress.set(0)
        self.status_label.configure(text="已清空")

    # ---------- 檔名修改 ----------
    def _apply_rename(self):
        new_base = self.rename_entry_var.get().strip()
        if not new_base:
            messagebox.showwarning("提示", "請輸入新的檔名或前綴詞。")
            return
        for ch in r'\/:*?"<>|':
            new_base = new_base.replace(ch, "_")

        if self.rename_mode_var.get() == "single":
            if self.selected_idx is None:
                messagebox.showwarning("提示", "請先在清單中選取一個檔案。")
                return
            self.items[self.selected_idx]["out_name"] = new_base
            self._refresh_listbox()
            self._on_select_item()
        else:
            if not self.items:
                return
            digits = max(2, len(str(len(self.items))))
            for i, item in enumerate(self.items, start=1):
                item["out_name"] = f"{new_base}{i:0{digits}d}"
            self._refresh_listbox()
            if self.selected_idx is not None:
                self._on_select_item()

    # ---------- 輸出資料夾 ----------
    def _choose_output_dir(self):
        folder = filedialog.askdirectory(title="選擇輸出資料夾")
        if folder:
            self.custom_out_dir.set(folder)
            self.out_mode_var.set("custom")

    # ---------- OCR 核心（自動偵測 GPU / CPU）----------
    def _get_reader(self, lang_key):
        langs, _, _ = LANG_OPTIONS[lang_key]
        cache_key = ",".join(langs)
        if cache_key not in self.readers:
            import torch
            use_gpu = torch.cuda.is_available()
            mode_text = "GPU 加速" if use_gpu else "CPU"
            self.after(0, lambda: self.status_label.configure(text=f"載入 {lang_key} 模型中 ({mode_text})..."))

            # 取得 .exe 或腳本所在資料夾的 models 子資料夾
            base_dir = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent
            model_dir = base_dir / "models"
            model_dir.mkdir(exist_ok=True)

            # 指定模型目錄並關閉自動下載（完全離線）
            self.readers[cache_key] = easyocr.Reader(
                langs,
                gpu=use_gpu,
                model_storage_directory=str(model_dir),
                download_enabled=False,
            )
        return self.readers[cache_key]

    def _run_ocr_on_path(self, path_str, lang_key):
        reader = self._get_reader(lang_key)
        _, allowlist, _ = LANG_OPTIONS[lang_key]
        with Image.open(path_str) as img:
            img = ImageOps.exif_transpose(img).convert("RGB")
            arr = np.array(img)
        kwargs = {"detail": 0, "paragraph": True}
        if allowlist:
            kwargs["allowlist"] = allowlist
        results = reader.readtext(arr, **kwargs)
        return "\n".join(results)

    def _preview_ocr_current(self):
        if self.selected_idx is None or self.is_running:
            return
        idx = self.selected_idx
        item = self.items[idx]
        lang_key = item["target_lang"]

        def task():
            try:
                text = self._run_ocr_on_path(item["path"], lang_key)
                item["text"] = text
                item["done_lang"] = lang_key
                self.after(0, lambda: self._update_preview_after_ocr(idx, text))
            except Exception as e:
                self.after(0, lambda err=str(e): messagebox.showerror("辨識失敗", err))

        self.status_label.configure(text=f"以「{lang_key}」辨識預覽中...")
        threading.Thread(target=task, daemon=True).start()

    def _update_preview_after_ocr(self, idx, text):
        self._refresh_listbox()
        if self.selected_idx == idx:
            self.text_box.delete("1.0", tk.END)
            self.text_box.insert("1.0", text)
        self.status_label.configure(text="預覽辨識完成")

    # ---------- 批次輸出與控制 ----------
    def _start_export(self):
        if not self.items:
            messagebox.showwarning("提示", "請先加入至少一張圖片。")
            return
        if self.out_mode_var.get() == "custom" and not self.custom_out_dir.get().strip():
            messagebox.showwarning("提示", "請先選擇自訂輸出資料夾。")
            return

        self.is_running = True
        self.stop_event.clear()
        self.pause_event.set()
        self.btn_start.configure(state="disabled")
        self.btn_pause.configure(state="normal", text="暫停")
        self.btn_stop.configure(state="normal")
        self.progress.set(0)

        self.worker_thread = threading.Thread(target=self._export_worker, daemon=True)
        self.worker_thread.start()

    def _toggle_pause(self):
        if self.pause_event.is_set():
            self.pause_event.clear()
            self.btn_pause.configure(text="繼續")
            self.status_label.configure(text="已暫停")
        else:
            self.pause_event.set()
            self.btn_pause.configure(text="暫停")
            self.status_label.configure(text="繼續輸出中...")

    def _stop_export(self):
        self.stop_event.set()
        self.pause_event.set()
        self.status_label.configure(text="正在停止...")

    def _export_worker(self):
        total = len(self.items)
        out_mode = self.out_mode_var.get()
        custom_dir = self.custom_out_dir.get().strip()
        copy_img = self.copy_img_var.get()
        opened_folders = set()

        try:
            for idx, item in enumerate(self.items):
                if self.stop_event.is_set():
                    break
                self.pause_event.wait()
                if self.stop_event.is_set():
                    break

                lang_key = item["target_lang"]
                short_lang = LANG_OPTIONS[lang_key][2]
                self.after(
                    0,
                    lambda i=idx, name=item["out_name"], sl=short_lang: self.status_label.configure(
                        text=f"處理中 ({i+1}/{total}) [{sl}]: {name}"
                    )
                )

                # 若尚未辨識或語言已變更，重新執行 OCR；否則保留使用者已微調的文字
                if item["text"] is None or item["done_lang"] != lang_key:
                    item["text"] = self._run_ocr_on_path(item["path"], lang_key)
                    item["done_lang"] = lang_key

                # 決定 OK 資料夾路徑
                base_dir = Path(item["path"]).parent if out_mode == "source" else Path(custom_dir)
                ok_dir = base_dir / "OK"
                ok_dir.mkdir(parents=True, exist_ok=True)
                opened_folders.add(str(ok_dir))

                # 寫入 TXT
                txt_path = ok_dir / f"{item['out_name']}.txt"
                txt_path.write_text(item["text"], encoding="utf-8")

                # 視需求複製原圖
                if copy_img:
                    src = Path(item["path"])
                    dst = ok_dir / f"{item['out_name']}{src.suffix}"
                    shutil.copy2(src, dst)

                self.after(0, lambda p=(idx + 1) / total: (self.progress.set(p), self._refresh_listbox()))

            if self.stop_event.is_set():
                self.after(0, lambda: self.status_label.configure(text="已停止/取消"))
            else:
                self.after(0, lambda: self.status_label.configure(text=f"全部完成！共輸出 {total} 個檔案"))
                for folder in opened_folders:
                    self._open_folder(folder)
        except Exception as e:
            self.after(0, lambda err=str(e): messagebox.showerror("輸出發生錯誤", err))
        finally:
            self.after(0, self._reset_controls)

    def _reset_controls(self):
        self.is_running = False
        self.btn_start.configure(state="normal")
        self.btn_pause.configure(state="disabled", text="暫停")
        self.btn_stop.configure(state="disabled")

    def _open_folder(self, folder_path):
        try:
            if sys.platform == "win32":
                os.startfile(folder_path)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", folder_path])
            else:
                subprocess.Popen(["xdg-open", folder_path])
        except Exception:
            pass


if __name__ == "__main__":
    app = ImageOCRApp()
    app.mainloop()
