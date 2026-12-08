#!/usr/bin/env python3
"""Render a visual benchmark score dashboard PNG (eval_scores.png) using Pillow."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import subprocess
from typing import Any

from PIL import Image, ImageDraw, ImageFont


CANVAS_WIDTH = 1600
MARGIN_X = 40
CARD_GAP = 24

BG_COLOR = "#F4F6F9"
HEADER_BG = "#162032"
CARD_BG = "#FFFFFF"
CARD_BORDER = "#E2E8F0"
TRACK_BG = "#E5E7EB"
TEXT_PRIMARY = "#0F172A"
TEXT_SECONDARY = "#475569"
TEXT_MUTED = "#64748B"

COLOR_GREEN = "#10B981"
COLOR_AMBER = "#F59E0B"
COLOR_RED = "#EF4444"
COLOR_BLUE = "#3B82F6"
COLOR_LIGHT_BLUE = "#93C5FD"

DEFAULT_PHASE_COLORS: dict[str, tuple[str, str]] = {
    "P1_port_placement": ("#6366F1", "P1 建立戳孔"),
    "P2_adhesiolysis": ("#0EA5E9", "P2 粘连分离"),
    "P3_calot_dissection": ("#F59E0B", "P3 三角解剖"),
    "P4_vessel_duct_transection": ("#EC4899", "P4 血管/胆管离断"),
    "P5_gallbladder_bed_dissection": ("#10B981", "P5 胆囊床剥离"),
    "P6_specimen_retrieval": ("#8B5CF6", "P6 标本取出"),
    "P7_hemostasis_cleaning_evacuation": ("#EF4444", "P7 止血清理排烟"),
    "P8_final_inspection_closure": ("#14B8A6", "P8 复查撤镜"),
    "OTHER": ("#94A3B8", "OTHER 其他"),
    "UNLABELED": ("#CBD5E1", "UNLABELED 未覆盖"),
}

PHASE_COLORS = DEFAULT_PHASE_COLORS


@lru_cache(maxsize=1)
def _find_cjk_font_path() -> str | None:
    candidates = [
        Path.home() / ".fonts" / "SourceHanSansSC-Regular.otf",
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    try:
        proc = subprocess.run(
            ["fc-match", ":lang=zh", "-f", "%{file}"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        font_file = proc.stdout.strip()
        if proc.returncode == 0 and font_file and Path(font_file).is_file():
            return font_file
    except Exception:
        pass
    return None


@lru_cache(maxsize=32)
def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    font_path = _find_cjk_font_path()
    if font_path:
        try:
            return ImageFont.truetype(font_path, size=size)
        except Exception:
            pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _text_size(draw: ImageDraw.ImageDraw, text: str, font: Any) -> tuple[int, int]:
    bbox = draw.textbbox((0, 0), text, font=font)
    return int(bbox[2] - bbox[0]), int(bbox[3] - bbox[1])


def _truncate_px(draw: ImageDraw.ImageDraw, text: str, font: Any, max_px: int) -> str:
    if _text_size(draw, text, font)[0] <= max_px:
        return text
    out = ""
    for ch in text:
        cand = out + ch + "..."
        if _text_size(draw, cand, font)[0] > max_px:
            return (out + "...") if out else "..."
        out += ch
    return out


def _score_color(val_0_100: float) -> str:
    if val_0_100 >= 75.0:
        return COLOR_GREEN
    if val_0_100 >= 45.0:
        return COLOR_AMBER
    return COLOR_RED


def _draw_progress_bar(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    w: int,
    h: int,
    ratio: float,
    fill_color: str,
    track_color: str = TRACK_BG,
) -> None:
    r = max(2, h // 2)
    draw.rounded_rectangle((x, y, x + w, y + h), radius=r, fill=track_color)
    clamped = min(1.0, max(0.0, float(ratio)))
    if clamped > 0.0:
        fill_w = max(h, int(round(w * clamped)))
        draw.rounded_rectangle((x, y, x + min(w, fill_w), y + h), radius=r, fill=fill_color)


def _draw_pill(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    text: str,
    bg: str,
    fg: str,
    font: Any,
    pad_x: int = 12,
    height: int = 28,
) -> int:
    tw, th = _text_size(draw, text, font)
    pw = tw + pad_x * 2
    draw.rounded_rectangle((x, y, x + pw, y + height), radius=height // 2, fill=bg)
    draw.text((x + pad_x, y + (height - th) // 2 - 2), text, font=font, fill=fg)
    return pw


def _resolve_phase_palette(report: dict[str, Any]) -> dict[str, tuple[str, str]]:
    custom = report.get("phase_palette")
    if isinstance(custom, dict) and custom:
        palette: dict[str, tuple[str, str]] = {}
        for code, info in custom.items():
            if isinstance(info, dict):
                palette[code] = (str(info.get("color", "#64748B")), str(info.get("label", code)))
            elif isinstance(info, (list, tuple)) and len(info) >= 2:
                palette[code] = (str(info[0]), str(info[1]))
        palette.setdefault("OTHER", ("#94A3B8", "OTHER 其他"))
        palette.setdefault("UNLABELED", ("#CBD5E1", "UNLABELED 未覆盖"))
        return palette
    return DEFAULT_PHASE_COLORS


def _draw_timeline_section(
    draw: ImageDraw.ImageDraw,
    timeline_y: int,
    inner_w: int,
    evaluated_videos: list[str],
    gt_segs_all: list[dict[str, Any]],
    norm_preds: list[dict[str, Any]],
    palette: dict[str, tuple[str, str]],
    f_section: Any,
    f_label: Any,
    f_tiny: Any,
    title_text: str = "手术阶段时序对齐对比 (专家 GT vs 模型预测)",
) -> int:
    max_vids_shown = 12
    shown_videos = evaluated_videos[:max_vids_shown]
    per_vid_tl_h = 74

    # Measure legend rows (wrap cleanly if wider than inner_w - 48)
    leg_rows = 1
    cx = MARGIN_X + 24
    right_limit = MARGIN_X + inner_w - 24
    for _, (_, pname) in palette.items():
        lw, _ = _text_size(draw, pname, f_tiny)
        item_w = lw + 34
        if cx + item_w > right_limit:
            leg_rows += 1
            cx = MARGIN_X + 24
        cx += item_w

    legend_block_h = 26 * leg_rows
    timeline_h = 76 + legend_block_h + max(1, len(shown_videos)) * per_vid_tl_h

    draw.rounded_rectangle(
        (MARGIN_X, timeline_y, MARGIN_X + inner_w, timeline_y + timeline_h),
        radius=14, fill=CARD_BG, outline=CARD_BORDER, width=1,
    )
    if len(evaluated_videos) > max_vids_shown:
        title_text = f"{title_text}（展示前 {max_vids_shown}/{len(evaluated_videos)} 台）"
    draw.text((MARGIN_X + 24, timeline_y + 18), title_text, font=f_section, fill=TEXT_PRIMARY, stroke_width=1, stroke_fill=TEXT_PRIMARY)

    leg_x = MARGIN_X + 24
    leg_y = timeline_y + 52
    for _, (pcol, pname) in palette.items():
        lw, _ = _text_size(draw, pname, f_tiny)
        item_w = lw + 34
        if leg_x + item_w > right_limit:
            leg_x = MARGIN_X + 24
            leg_y += 26
        draw.rounded_rectangle((leg_x, leg_y + 3, leg_x + 14, leg_y + 17), radius=3, fill=pcol)
        draw.text((leg_x + 19, leg_y + 1), pname, font=f_tiny, fill=TEXT_SECONDARY)
        leg_x += item_w

    strip_x0 = MARGIN_X + 215
    strip_w = inner_w - 245
    strips_top = timeline_y + 62 + legend_block_h

    for v_idx, vid in enumerate(shown_videos):
        vy = strips_top + v_idx * per_vid_tl_h
        gt_segs = [d for d in gt_segs_all if d.get("video_id") == vid and d.get("start_sec") is not None]
        pr_segs = [p for p in norm_preds if p.get("video_id") == vid]
        max_sec = max(
            max((float(s["end_sec"]) for s in gt_segs), default=0.0),
            max((float(s["end_sec"]) for s in pr_segs), default=0.0),
            1.0,
        )
        draw.text((MARGIN_X + 24, vy + 14), f"{vid} ({max_sec:.0f}s)", font=f_label, fill=TEXT_PRIMARY)
        draw.text((strip_x0 - 44, vy + 2), "GT", font=f_tiny, fill=TEXT_SECONDARY)
        draw.text((strip_x0 - 44, vy + 28), "Pred", font=f_tiny, fill=TEXT_SECONDARY)

        unlabeled_col = palette.get("UNLABELED", ("#CBD5E1", ""))[0]
        other_col = palette.get("OTHER", ("#94A3B8", ""))[0]
        draw.rounded_rectangle((strip_x0, vy, strip_x0 + strip_w, vy + 20), radius=4, fill=unlabeled_col)
        draw.rounded_rectangle((strip_x0, vy + 26, strip_x0 + strip_w, vy + 46), radius=4, fill=unlabeled_col)

        for s in gt_segs:
            x1 = strip_x0 + int(round((float(s["start_sec"]) / max_sec) * strip_w))
            x2 = strip_x0 + int(round((float(s["end_sec"]) / max_sec) * strip_w))
            if x2 > x1:
                col = palette.get(str(s.get("standard_phase_code", "")), (other_col, ""))[0]
                draw.rectangle((x1, vy, x2, vy + 20), fill=col, outline="#FFFFFF", width=1)
        for p in pr_segs:
            x1 = strip_x0 + int(round((float(p["start_sec"]) / max_sec) * strip_w))
            x2 = strip_x0 + int(round((float(p["end_sec"]) / max_sec) * strip_w))
            if x2 > x1:
                col = palette.get(str(p.get("standard_phase_code", "")), (other_col, ""))[0]
                draw.rectangle((x1, vy + 26, x2, vy + 46), fill=col, outline="#FFFFFF", width=1)

        draw.text((strip_x0, vy + 49), "0s", font=f_tiny, fill=TEXT_MUTED)
        end_lbl = f"{max_sec:.0f}s"
        ew, _ = _text_size(draw, end_lbl, f_tiny)
        draw.text((strip_x0 + strip_w - ew, vy + 49), end_lbl, font=f_tiny, fill=TEXT_MUTED)

    return timeline_h


def _render_cholect50_chart(report: dict[str, Any], out_path: Path) -> Path:
    """Render 4-score + triplet breakdown + 7-phase timeline PNG for CholecT50 mode."""
    f_title = _load_font(30)
    f_subtitle = _load_font(16)
    f_card_title = _load_font(17)
    f_big_num = _load_font(44)
    f_section = _load_font(20)
    f_label = _load_font(15)
    f_small = _load_font(13)
    f_tiny = _load_font(12)

    evaluated_videos: list[str] = list(report.get("evaluated_videos") or [])
    per_vid_summary: list[dict[str, Any]] = list(report.get("per_video_summary") or [])
    top_triplets: list[dict[str, Any]] = list(report.get("top_triplet_breakdown") or [])
    multi_video = len(per_vid_summary) > 1
    detail_rows = per_vid_summary[:25] if multi_video else top_triplets[:15]

    palette = _resolve_phase_palette(report)
    gt_segs_all = list(report.get("gt_phases_for_plot") or [])
    norm_preds = list(report.get("normalized_predicted_phases") or [])

    # Measure canvas height
    header_h = 110
    top_cards_y = header_h + 24
    top_cards_h = 160
    mid_y = top_cards_y + top_cards_h + 24
    mid_h = 310
    timeline_y = mid_y + mid_h + 24

    dummy = Image.new("RGB", (CANVAS_WIDTH, 200), BG_COLOR)
    dummy_draw = ImageDraw.Draw(dummy)
    inner_w = CANVAS_WIDTH - MARGIN_X * 2
    # Compute exact timeline height using a small pass or draw after allocating max, let's measure legend first:
    leg_rows = 1
    cx = MARGIN_X + 24
    right_limit = MARGIN_X + inner_w - 24
    for _, (_, pname) in palette.items():
        lw, _ = _text_size(dummy_draw, pname, f_tiny)
        if cx + lw + 34 > right_limit:
            leg_rows += 1
            cx = MARGIN_X + 24
        cx += lw + 34
    timeline_h = 76 + 26 * leg_rows + max(1, min(12, len(evaluated_videos))) * 74

    detail_y = timeline_y + timeline_h + 24
    row_h = 44
    detail_h = 92 + max(1, len(detail_rows)) * row_h
    canvas_h = detail_y + detail_h + 36

    img = Image.new("RGB", (CANVAS_WIDTH, canvas_h), BG_COLOR)
    draw = ImageDraw.Draw(img)

    # 1. Header Banner
    am = report.get("action_metrics") or {}
    draw.rectangle((0, 0, CANVAS_WIDTH, header_h), fill=HEADER_BG)
    title = f"腹腔镜手术视频标注 Benchmark 评测看板（CholecT50 模式）— {report.get('case_id', 'unknown')}"
    draw.text((MARGIN_X, 20), title, font=f_title, fill="#FFFFFF", stroke_width=1, stroke_fill="#FFFFFF")
    scope_disp = str(report.get("evaluation_scope", "full"))
    if len(scope_disp) > 64:
        scope_disp = scope_disp[:61] + "..."
    subtitle = (
        f"被测模型: {report.get('model_name', 'unknown')}    |    "
        f"动作路径: {am.get('action_input_mode', 'numeric')}    |    "
        f"评测范围: {scope_disp}"
    )
    draw.text((MARGIN_X, 66), subtitle, font=f_subtitle, fill="#CBD5E1")

    # 2. Top 4 Score Cards
    card_w = (inner_w - CARD_GAP * 3) // 4
    hal_val = report.get("hallucination_score")
    top_specs: list[tuple[str, float | None, str]] = [
        ("综合总分 (overall)", float(report.get("overall_score", 0.0)), "0.4 × 时序 + 0.6 × 动作"),
        ("时序分割分 (temporal)", float(report.get("temporal_score", 0.0)), "7 阶段边界与顺序"),
        (
            "细微动作分 (action)",
            float(report.get("action_score", 0.0)),
            f"原始分 raw={float(am.get('action_score_raw', 0.0)):.2f} (方式A扣分后)",
        ),
        (
            "防幻觉安全分 (safety)",
            float(hal_val) if hal_val is not None else None,
            "100 × (1 - H_rate), 越低越危险",
        ),
    ]
    for i, (ctitle, cval, csub) in enumerate(top_specs):
        cx = MARGIN_X + i * (card_w + CARD_GAP)
        cy = top_cards_y
        draw.rounded_rectangle((cx, cy, cx + card_w, cy + top_cards_h), radius=14, fill=CARD_BG, outline=CARD_BORDER, width=1)
        draw.text((cx + 20, cy + 16), ctitle, font=f_card_title, fill=TEXT_PRIMARY, stroke_width=1, stroke_fill=TEXT_PRIMARY)
        if cval is None:
            draw.text((cx + 20, cy + 48), "N/A", font=f_big_num, fill=TEXT_MUTED)
            _draw_progress_bar(draw, cx + 20, cy + 110, card_w - 40, 11, 0.0, TEXT_MUTED)
        else:
            color = _score_color(cval)
            num_str = f"{cval:.2f}"
            draw.text((cx + 20, cy + 48), num_str, font=f_big_num, fill=color, stroke_width=1, stroke_fill=color)
            nw, _ = _text_size(draw, num_str, f_big_num)
            draw.text((cx + 28 + nw, cy + 74), "/ 100", font=f_small, fill=TEXT_MUTED)
            _draw_progress_bar(draw, cx + 20, cy + 110, card_w - 40, 11, cval / 100.0, color)
        draw.text((cx + 20, cy + 130), csub, font=f_tiny, fill=TEXT_SECONDARY)

    # 3. Middle Row: Left Temporal + Right Disentangled IVT & Hallucination Gate
    half_w = (inner_w - CARD_GAP) // 2
    tm = report.get("temporal_metrics") or {}
    diag = report.get("diagnostics") or {}
    df1 = am.get("disentangled_f1") or {}
    hm = am.get("hallucination_metrics")
    conv = am.get("conversion_stats") or {}

    lx, ly = MARGIN_X, mid_y
    draw.rounded_rectangle((lx, ly, lx + half_w, ly + mid_h), radius=14, fill=CARD_BG, outline=CARD_BORDER, width=1)
    draw.text((lx + 24, ly + 18), "宏观阶段时序分割指标 (0–1)", font=f_section, fill=TEXT_PRIMARY, stroke_width=1, stroke_fill=TEXT_PRIMARY)
    t_bars = [
        ("Macro-F1@±5s (权重 0.5)", float(tm.get("relaxed_macro_f1_5s", 0.0))),
        ("Segmental F1@25 (权重 0.3)", float(tm.get("segmental_f1_25", 0.0))),
        ("EditScore (权重 0.2)", float(tm.get("edit_score", 0.0))),
        ("严格帧准确率 (Strict Acc)", float(diag.get("strict_frame_acc", 0.0))),
        ("阶段宏平均 IoU (mIoU)", float(tm.get("phase_macro_jaccard", 0.0))),
    ]
    for idx, (bname, bval) in enumerate(t_bars):
        by = ly + 64 + idx * 36
        draw.text((lx + 24, by), bname, font=f_label, fill=TEXT_SECONDARY)
        _draw_progress_bar(draw, lx + 250, by + 4, half_w - 350, 13, bval, _score_color(bval * 100.0))
        draw.text((lx + half_w - 84, by), f"{bval:.3f}", font=f_label, fill=TEXT_PRIMARY)

    diag_line = (
        f"漏标率 UNLABELED: {float(diag.get('unlabeled_ratio', 0.0)) * 100:.1f}%   |   "
        f"Phase 丢弃/裁重: {int(diag.get('invalid_segments_dropped', 0))}/{int(diag.get('overlap_trimmed_count', 0))}   |   "
        f"Action 丢弃: {int(conv.get('invalid_actions_dropped', 0))}"
    )
    draw.rounded_rectangle((lx + 24, ly + mid_h - 46, lx + half_w - 24, ly + mid_h - 14), radius=8, fill="#F8FAFC", outline=CARD_BORDER)
    draw.text((lx + 38, ly + mid_h - 40), diag_line, font=f_small, fill=TEXT_SECONDARY)

    rx, ry = MARGIN_X + half_w + CARD_GAP, mid_y
    draw.rounded_rectangle((rx, ry, rx + half_w, ry + mid_h), radius=14, fill=CARD_BG, outline=CARD_BORDER, width=1)
    draw.text((rx + 24, ry + 18), "三元组解耦 F1 与区间定位 (0–1)", font=f_section, fill=TEXT_PRIMARY, stroke_width=1, stroke_fill=TEXT_PRIMARY)
    a_bars = [
        ("I  器械 (Instrument F1)", float(df1.get("I_instrument", 0.0))),
        ("V  动词 (Verb F1)", float(df1.get("V_verb", 0.0))),
        ("T  目标 (Target F1)", float(df1.get("T_target", 0.0))),
        ("IV 器械-动作对 (Pair F1)", float(df1.get("IV_pair", 0.0))),
        ("IT 器械-目标对 (Pair F1)", float(df1.get("IT_pair", 0.0))),
        ("IVT 精确三元组 (Macro-F1)", float(df1.get("IVT_triplet", 0.0))),
        ("Action-Seg-F1@25 (区间定位)", float(am.get("action_seg_f1_25", 0.0))),
    ]
    for idx, (bname, bval) in enumerate(a_bars):
        by = ry + 56 + idx * 27
        draw.text((rx + 24, by), bname, font=f_small, fill=TEXT_SECONDARY)
        _draw_progress_bar(draw, rx + 250, by + 3, half_w - 350, 11, bval, _score_color(bval * 100.0))
        draw.text((rx + half_w - 84, by), f"{bval:.3f}", font=f_small, fill=TEXT_PRIMARY)

    if hm:
        r1 = float(hm["h_c1_anat_combo"]["rate"]) * 100.0
        r2 = float(hm["h_c2_irrev_fab"]["rate"]) * 100.0
        r3 = float(hm["h_c3_empty_frame"]["rate"]) * 100.0
        phal = float(hm["penalty_factor"])
        has_hal = (r1 + r2 + r3) > 0.0
        h_bg = "#FEE2E2" if has_hal else "#D1FAE5"
        h_fg = "#B91C1C" if has_hal else "#047857"
        hal_txt = f"幻觉率: 管道/非法 H_C1={r1:.1f}% | 不可逆 H_C2={r2:.1f}% | 空/黑屏 H_C3={r3:.1f}% | p_hal={phal:.3f}"
    else:
        h_bg, h_fg = "#FEF3C7", "#B45309"
        hal_txt = "未提供 actions[] 预测，Action 得 0 分，防幻觉分记 N/A"
    draw.rounded_rectangle((rx + 24, ry + mid_h - 46, rx + half_w - 24, ry + mid_h - 14), radius=8, fill=h_bg)
    draw.text((rx + 36, ry + mid_h - 40), hal_txt, font=f_small, fill=h_fg)

    # 4. Timeline Strip Card
    _draw_timeline_section(
        draw, timeline_y, inner_w, evaluated_videos, gt_segs_all, norm_preds,
        palette, f_section, f_label, f_tiny,
        title_text="CholecT50 宏观 7 阶段时序对齐对比 (专家 GT vs 模型预测)",
    )

    # 5. Bottom Detail Card (Per-video leaderboard if multi-video, else Top Triplets)
    draw.rounded_rectangle((MARGIN_X, detail_y, MARGIN_X + inner_w, detail_y + detail_h), radius=14, fill=CARD_BG, outline=CARD_BORDER, width=1)
    if multi_video:
        draw.text((MARGIN_X + 24, detail_y + 18), f"逐视频评测结果汇总（展示 {len(detail_rows)}/{len(per_vid_summary)} 台）", font=f_section, fill=TEXT_PRIMARY, stroke_width=1, stroke_fill=TEXT_PRIMARY)
        hdr_y = detail_y + 54
        draw.text((MARGIN_X + 28, hdr_y), "视频 ID (时长)", font=f_small, fill=TEXT_MUTED)
        draw.text((MARGIN_X + 260, hdr_y), "综合总分", font=f_small, fill=TEXT_MUTED)
        draw.text((MARGIN_X + 430, hdr_y), "时序分割分", font=f_small, fill=TEXT_MUTED)
        draw.text((MARGIN_X + 610, hdr_y), "细微动作分 (raw)", font=f_small, fill=TEXT_MUTED)
        draw.text((MARGIN_X + 830, hdr_y), "防幻觉安全分", font=f_small, fill=TEXT_MUTED)
        draw.text((MARGIN_X + 1020, hdr_y), "Macro-F1_IVT", font=f_small, fill=TEXT_MUTED)
        draw.text((MARGIN_X + 1230, hdr_y), "Action-Seg-F1@25", font=f_small, fill=TEXT_MUTED)
        for idx, vs in enumerate(detail_rows):
            ry_row = detail_y + 82 + idx * row_h
            if idx % 2 == 0:
                draw.rounded_rectangle((MARGIN_X + 16, ry_row - 4, MARGIN_X + inner_w - 16, ry_row + row_h - 8), radius=8, fill="#F8FAFC")
            draw.text((MARGIN_X + 28, ry_row + 8), f"{vs['video_id']} ({vs['duration_sec']:.0f}s)", font=f_label, fill=TEXT_PRIMARY)
            draw.text((MARGIN_X + 265, ry_row + 8), f"{vs['overall_score']:.2f}", font=f_label, fill=_score_color(vs["overall_score"]))
            draw.text((MARGIN_X + 435, ry_row + 8), f"{vs['temporal_score']:.2f}", font=f_label, fill=TEXT_SECONDARY)
            draw.text((MARGIN_X + 615, ry_row + 8), f"{vs['action_score']:.2f} ({vs['action_score_raw']:.2f})", font=f_label, fill=TEXT_SECONDARY)
            hs = f"{vs['hallucination_score']:.2f}" if vs.get("hallucination_score") is not None else "N/A"
            draw.text((MARGIN_X + 835, ry_row + 8), hs, font=f_label, fill=TEXT_SECONDARY)
            draw.text((MARGIN_X + 1030, ry_row + 8), f"{vs['macro_f1_ivt']:.4f}", font=f_label, fill=TEXT_SECONDARY)
            draw.text((MARGIN_X + 1245, ry_row + 8), f"{vs['action_seg_f1_25']:.4f}", font=f_label, fill=TEXT_SECONDARY)
    else:
        draw.text((MARGIN_X + 24, detail_y + 18), "高频 / 关键三元组 <Instrument, Verb, Target> 命中明细 (Top 15)", font=f_section, fill=TEXT_PRIMARY, stroke_width=1, stroke_fill=TEXT_PRIMARY)
        hdr_y = detail_y + 54
        draw.text((MARGIN_X + 28, hdr_y), "ID  <Instrument, Verb, Target>", font=f_small, fill=TEXT_MUTED)
        draw.text((MARGIN_X + 490, hdr_y), "Frame F1 (深蓝) / Action-Seg-F1@25 (绿) [0–1]", font=f_small, fill=TEXT_MUTED)
        draw.text((MARGIN_X + 1230, hdr_y), "GT 帧数", font=f_small, fill=TEXT_MUTED)
        draw.text((MARGIN_X + 1365, hdr_y), "Pred 帧数", font=f_small, fill=TEXT_MUTED)
        for idx, row in enumerate(detail_rows):
            ry_row = detail_y + 82 + idx * row_h
            if idx % 2 == 0:
                draw.rounded_rectangle((MARGIN_X + 16, ry_row - 4, MARGIN_X + inner_w - 16, ry_row + row_h - 8), radius=8, fill="#F8FAFC")
            lbl = _truncate_px(draw, f"#{row['triplet_id']:02d}  {row['triplet_name']}", f_label, 440)
            draw.text((MARGIN_X + 28, ry_row + 8), lbl, font=f_label, fill=TEXT_PRIMARY)
            ff1 = float(row["frame_f1"])
            sf1 = float(row["seg_f1_25"])
            bar_x = MARGIN_X + 490
            bar_w = 540
            _draw_progress_bar(draw, bar_x, ry_row + 4, bar_w, 11, ff1, COLOR_BLUE)
            _draw_progress_bar(draw, bar_x, ry_row + 20, bar_w, 11, sf1, COLOR_GREEN)
            draw.text((bar_x + bar_w + 14, ry_row + 1), f"F1={ff1:.3f}", font=f_tiny, fill=TEXT_SECONDARY)
            draw.text((bar_x + bar_w + 14, ry_row + 17), f"Seg={sf1:.3f}", font=f_tiny, fill=TEXT_SECONDARY)
            draw.text((MARGIN_X + 1240, ry_row + 8), f"{int(row['gt_frames'])}", font=f_label, fill=TEXT_SECONDARY)
            draw.text((MARGIN_X + 1375, ry_row + 8), f"{int(row['pred_frames'])}", font=f_label, fill=TEXT_SECONDARY)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="PNG")
    return out_path


def render_score_chart(report: dict[str, Any], out_path: Path) -> Path:
    """Render an informative benchmark score dashboard PNG to out_path (dispatches by benchmark_mode)."""
    if report.get("benchmark_mode") == "cholect50":
        return _render_cholect50_chart(report, out_path)

    f_title = _load_font(30)
    f_subtitle = _load_font(16)
    f_card_title = _load_font(18)
    f_big_num = _load_font(48)
    f_section = _load_font(20)
    f_label = _load_font(15)
    f_small = _load_font(13)
    f_tiny = _load_font(12)

    evaluated_videos: list[str] = list(report.get("evaluated_videos") or [])
    if not evaluated_videos:
        vids_seen = [d.get("video_id") for d in report.get("per_phase_details", []) if d.get("video_id")]
        evaluated_videos = list(dict.fromkeys(vids_seen))
    per_phase: list[dict[str, Any]] = list(report.get("per_phase_details") or [])
    palette = _resolve_phase_palette(report)

    header_h = 110
    top_cards_y = header_h + 24
    top_cards_h = 165
    mid_y = top_cards_y + top_cards_h + 24
    mid_h = 285

    timeline_y = mid_y + mid_h + 24
    per_vid_tl_h = 74
    timeline_h = 110 + max(1, len(evaluated_videos)) * per_vid_tl_h

    phase_y = timeline_y + timeline_h + 24
    phase_row_h = 56
    phase_h = 90 + max(1, len(per_phase)) * phase_row_h
    canvas_h = phase_y + phase_h + 36

    img = Image.new("RGB", (CANVAS_WIDTH, canvas_h), BG_COLOR)
    draw = ImageDraw.Draw(img)

    # 1. Header Banner
    draw.rectangle((0, 0, CANVAS_WIDTH, header_h), fill=HEADER_BG)
    title = f"腹腔镜手术视频标注 Benchmark 评测看板 — {report.get('case_id', 'unknown')}"
    draw.text((MARGIN_X, 20), title, font=f_title, fill="#FFFFFF", stroke_width=1, stroke_fill="#FFFFFF")
    scope_disp = str(report.get("evaluation_scope", "full"))
    if len(scope_disp) > 64:
        scope_disp = scope_disp[:61] + "..."
    subtitle = (
        f"被测模型: {report.get('model_name', 'unknown')}    |    "
        f"裁判模型: {report.get('judge_model', 'unknown')}    |    "
        f"评测范围: {scope_disp}"
    )
    draw.text((MARGIN_X, 66), subtitle, font=f_subtitle, fill="#CBD5E1")

    # 2. Top 3 Score Cards
    inner_w = CANVAS_WIDTH - MARGIN_X * 2
    card_w = (inner_w - CARD_GAP * 2) // 3
    top_specs = [
        ("综合总分 (overall_score)", float(report.get("overall_score", 0.0)), "0.4 × 时序分割 + 0.6 × 临床内容"),
        ("时序分割分 (temporal_score)", float(report.get("temporal_score", 0.0)), "宏观阶段边界、防碎片化与流程顺序"),
        ("临床内容分 (clinical_score)", float(report.get("clinical_score", 0.0)), "关系绑定四槽位、自洽 α_k 与幻觉扣分"),
    ]
    for i, (ctitle, cval, csub) in enumerate(top_specs):
        cx = MARGIN_X + i * (card_w + CARD_GAP)
        cy = top_cards_y
        color = _score_color(cval)
        draw.rounded_rectangle((cx, cy, cx + card_w, cy + top_cards_h), radius=14, fill=CARD_BG, outline=CARD_BORDER, width=1)
        draw.text((cx + 24, cy + 18), ctitle, font=f_card_title, fill=TEXT_PRIMARY, stroke_width=1, stroke_fill=TEXT_PRIMARY)
        num_str = f"{cval:.2f}"
        draw.text((cx + 24, cy + 48), num_str, font=f_big_num, fill=color, stroke_width=1, stroke_fill=color)
        nw, _ = _text_size(draw, num_str, f_big_num)
        draw.text((cx + 32 + nw, cy + 76), "/ 100", font=f_label, fill=TEXT_MUTED)
        _draw_progress_bar(draw, cx + 24, cy + 114, card_w - 48, 12, cval / 100.0, color)
        draw.text((cx + 24, cy + 134), csub, font=f_small, fill=TEXT_SECONDARY)

    # 3. Middle Row
    half_w = (inner_w - CARD_GAP) // 2
    tm = report.get("temporal_metrics") or {}
    cm = report.get("clinical_metrics") or {}
    diag = report.get("diagnostics") or {}
    slots = cm.get("slot_scores") or {}

    lx, ly = MARGIN_X, mid_y
    draw.rounded_rectangle((lx, ly, lx + half_w, ly + mid_h), radius=14, fill=CARD_BG, outline=CARD_BORDER, width=1)
    draw.text((lx + 24, ly + 18), "时序分割分项指标 (0–1)", font=f_section, fill=TEXT_PRIMARY, stroke_width=1, stroke_fill=TEXT_PRIMARY)
    t_bars = [
        ("Macro-F1@±5s (权重 0.5)", float(tm.get("relaxed_macro_f1_5s", 0.0))),
        ("Segmental F1@25 (权重 0.3)", float(tm.get("segmental_f1_25", 0.0))),
        ("EditScore (权重 0.2)", float(tm.get("edit_score", 0.0))),
        ("严格帧准确率 (Strict Acc)", float(diag.get("strict_frame_acc", 0.0))),
    ]
    for idx, (bname, bval) in enumerate(t_bars):
        by = ly + 66 + idx * 42
        draw.text((lx + 24, by), bname, font=f_label, fill=TEXT_SECONDARY)
        _draw_progress_bar(draw, lx + 250, by + 4, half_w - 350, 14, bval, _score_color(bval * 100.0))
        draw.text((lx + half_w - 84, by), f"{bval:.3f}", font=f_label, fill=TEXT_PRIMARY, stroke_width=1, stroke_fill=TEXT_PRIMARY)

    diag_line = (
        f"漏标率 UNLABELED: {float(diag.get('unlabeled_ratio', 0.0)) * 100:.1f}%   |   "
        f"非法段丢弃: {int(diag.get('invalid_segments_dropped', 0))}   |   "
        f"重叠裁剪: {int(diag.get('overlap_trimmed_count', 0))}"
    )
    draw.rounded_rectangle((lx + 24, ly + mid_h - 46, lx + half_w - 24, ly + mid_h - 14), radius=8, fill="#F8FAFC", outline=CARD_BORDER)
    draw.text((lx + 38, ly + mid_h - 40), diag_line, font=f_small, fill=TEXT_SECONDARY)

    rx, ry = MARGIN_X + half_w + CARD_GAP, mid_y
    draw.rounded_rectangle((rx, ry, rx + half_w, ry + mid_h), radius=14, fill=CARD_BG, outline=CARD_BORDER, width=1)
    draw.text((rx + 24, ry + 18), "临床四槽位与质量门控 (0–1)", font=f_section, fill=TEXT_PRIMARY, stroke_width=1, stroke_fill=TEXT_PRIMARY)
    c_bars = [
        ("S1 子步骤意图", float(slots.get("step_intent", 0.0))),
        ("S2 解剖目标", float(slots.get("anatomy", 0.0))),
        ("S3 器械与耗材", float(slots.get("instruments", 0.0))),
        ("S4 核心动作与现象", float(slots.get("actions_findings", 0.0))),
        ("平均时间覆盖率 c_k", float(cm.get("mean_coverage_c_k", 0.0))),
        ("平均语义自洽 α_k", float(cm.get("mean_coherence_alpha_k", 0.0))),
    ]
    for idx, (bname, bval) in enumerate(c_bars):
        by = ry + 58 + idx * 29
        draw.text((rx + 24, by), bname, font=f_small, fill=TEXT_SECONDARY)
        _draw_progress_bar(draw, rx + 210, by + 3, half_w - 310, 12, bval, _score_color(bval * 100.0))
        draw.text((rx + half_w - 84, by), f"{bval:.3f}", font=f_small, fill=TEXT_PRIMARY)

    hal_rate = float(cm.get("hallucination_rate", 0.0))
    hal_cnt = int(cm.get("hallucination_count", 0))
    hal_bg = "#FEE2E2" if hal_cnt > 0 else "#D1FAE5"
    hal_fg = "#B91C1C" if hal_cnt > 0 else "#047857"
    hal_text = f"幻觉红线触发率: {hal_rate * 100:.1f}% (累计触发 {hal_cnt} 次)"
    draw.rounded_rectangle((rx + 24, ry + mid_h - 46, rx + half_w - 24, ry + mid_h - 14), radius=8, fill=hal_bg)
    draw.text((rx + 38, ry + mid_h - 42), hal_text, font=f_label, fill=hal_fg)

    # 4. Timeline Strip Card
    norm_preds: list[dict[str, Any]] = list(report.get("normalized_predicted_phases") or [])
    _draw_timeline_section(
        draw, timeline_y, inner_w, evaluated_videos, per_phase, norm_preds,
        palette, f_section, f_label, f_tiny,
    )

    # 5. Per-Phase Clinical Breakdown Card
    draw.rounded_rectangle((MARGIN_X, phase_y, MARGIN_X + inner_w, phase_y + phase_h), radius=14, fill=CARD_BG, outline=CARD_BORDER, width=1)
    draw.text((MARGIN_X + 24, phase_y + 18), "逐阶段临床内容得分、语义自洽与幻觉红线明细", font=f_section, fill=TEXT_PRIMARY, stroke_width=1, stroke_fill=TEXT_PRIMARY)

    hdr_y = phase_y + 52
    draw.text((MARGIN_X + 24, hdr_y), "#  GT 阶段 (标准大类)", font=f_small, fill=TEXT_MUTED)
    draw.text((MARGIN_X + 490, hdr_y), "召回 R_k (浅蓝)  vs  阶段最终分 S_content,k (深色)  [0–1]", font=f_small, fill=TEXT_MUTED)
    draw.text((MARGIN_X + 1090, hdr_y), "覆盖率 c_k", font=f_small, fill=TEXT_MUTED)
    draw.text((MARGIN_X + 1210, hdr_y), "自洽系数 α_k", font=f_small, fill=TEXT_MUTED)
    draw.text((MARGIN_X + 1365, hdr_y), "幻觉红线", font=f_small, fill=TEXT_MUTED)

    for idx, ph in enumerate(per_phase):
        ry_row = phase_y + 82 + idx * phase_row_h
        if idx % 2 == 0:
            draw.rounded_rectangle((MARGIN_X + 16, ry_row - 4, MARGIN_X + inner_w - 16, ry_row + phase_row_h - 10), radius=8, fill="#F8FAFC")

        seq = ph.get("global_seq", idx + 1)
        std_code = str(ph.get("standard_phase_code", ""))
        short_std = std_code.split("_", 1)[0] if std_code else "-"
        p_label = _truncate_px(draw, f"#{seq} {ph.get('raw_phase_name_zh', ph.get('phase_id', ''))} [{short_std}]", f_label, 440)
        draw.text((MARGIN_X + 28, ry_row + 10), p_label, font=f_label, fill=TEXT_PRIMARY)

        r_k = float(ph.get("raw_recall_r_k", 0.0))
        s_k = float(ph.get("phase_content_score", 0.0))
        c_k = float(ph.get("coverage_c_k", 0.0))
        alpha_k = float(ph.get("coherence_alpha_k", 0.0))
        hals = list(ph.get("hallucinations_triggered") or [])

        bar_x = MARGIN_X + 490
        bar_w = 460
        _draw_progress_bar(draw, bar_x, ry_row + 5, bar_w, 12, r_k, COLOR_LIGHT_BLUE)
        _draw_progress_bar(draw, bar_x, ry_row + 23, bar_w, 12, s_k, _score_color(s_k * 100.0))
        draw.text((bar_x + bar_w + 14, ry_row + 1), f"R={r_k:.3f}", font=f_tiny, fill=TEXT_SECONDARY)
        draw.text((bar_x + bar_w + 14, ry_row + 19), f"S={s_k:.3f}", font=f_tiny, fill=TEXT_PRIMARY)

        draw.text((MARGIN_X + 1098, ry_row + 10), f"{c_k:.3f}", font=f_label, fill=TEXT_SECONDARY)

        if alpha_k >= 0.99:
            a_bg, a_fg = "#D1FAE5", "#047857"
        elif alpha_k >= 0.49:
            a_bg, a_fg = "#FEF3C7", "#B45309"
        else:
            a_bg, a_fg = "#FEE2E2", "#B91C1C"
        _draw_pill(draw, MARGIN_X + 1212, ry_row + 7, f"α = {alpha_k:.1f}", a_bg, a_fg, f_small)

        if hals:
            _draw_pill(draw, MARGIN_X + 1365, ry_row + 7, ",".join(hals), "#FEE2E2", "#B91C1C", f_small)
        else:
            _draw_pill(draw, MARGIN_X + 1365, ry_row + 7, "无幻觉", "#D1FAE5", "#047857", f_small)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="PNG")
    return out_path
