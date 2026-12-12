from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
from pathlib import Path


_MEDIA_CACHE: dict[tuple[str, int, int], dict] = {}


def _result(ok: bool, summary: dict, evidence_ids=None, data=None, error=None):
    return {
        "ok": ok,
        "summary": summary,
        "evidence_ids": list(evidence_ids or []),
        "data": data if data is not None else {},
        **({"error": str(error)} if error else {}),
    }


def _safe_ids(values):
    return sorted({str(value) for value in values if value not in (None, "")})


class CampaignTools:
    """Small, explicit tool surface used by the CampaignIQ orchestrator."""

    def __init__(self, store, dataset):
        self.store = store
        self.dataset = Path(dataset).resolve()

    def get_campaign_brief(self, request):
        campaign_id = request.get("campaign_id", "")
        brief_dir = self.dataset / "campaign_briefs"
        for path in sorted(brief_dir.glob("*.md")) if brief_dir.exists() else []:
            text = path.read_text(encoding="utf-8")
            if campaign_id and campaign_id in text:
                return _result(
                    True,
                    {"found": True, "campaign_id": campaign_id,
                     "path": path.relative_to(self.dataset).as_posix(), "characters": len(text)},
                    [campaign_id],
                    {"path": path.relative_to(self.dataset).as_posix(), "text": text,
                     "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()},
                )
        return _result(False, {"found": False, "campaign_id": campaign_id}, [], {"path": None, "text": ""}, "campaign brief not found")

    def query_performance(self, request):
        case_id, cutoff = request["case_id"], request["as_of"]
        scopes = self.store.rows(
            "SELECT * FROM scopesdb.case_scopes WHERE case_id=? ORDER BY scope_id", (case_id,)
        )
        deliveries = self.store.rows(
            """SELECT d.*, s.country,s.region,s.audience,s.platform,s.channel,s.device,s.os,
                      s.language,s.age_band,s.eligible,s.max_spend_usd AS scope_cap
               FROM deliverydb.delivery_report d
               JOIN scopesdb.case_scopes s ON s.scope_id=d.scope_id
               WHERE s.case_id=? AND d.delivery_date<=?
               ORDER BY d.delivery_date,d.delivery_id""",
            (case_id, cutoff),
        )
        delivery_ids = _safe_ids(d["delivery_id"] for d in deliveries)
        ad_ids = _safe_ids(d["ad_id"] for d in deliveries)
        scope_ids = _safe_ids(s["scope_id"] for s in scopes)
        ads = []
        if ad_ids:
            ad_marks = ",".join("?" for _ in ad_ids)
            ads = self.store.rows(f"SELECT * FROM adsdb.ads WHERE ad_id IN ({ad_marks}) ORDER BY ad_id", ad_ids)
        primary, secondary, limits, video_segments = [], [], [], []
        if delivery_ids:
            marks = ",".join("?" for _ in delivery_ids)
            primary = self.store.rows(
                f"SELECT * FROM outcomesdb.outcome_reports WHERE delivery_id IN ({marks}) AND event=? AND reported_on<=?",
                (*delivery_ids, request["success_event"], cutoff),
            )
            if request.get("secondary_metric"):
                secondary = self.store.rows(
                    f"SELECT * FROM secondarydb.secondary_reports WHERE delivery_id IN ({marks}) AND metric=? AND reported_on<=?",
                    (*delivery_ids, request["secondary_metric"], cutoff),
                )
            if scope_ids and ad_ids:
                scope_marks = ",".join("?" for _ in scope_ids)
                ad_marks = ",".join("?" for _ in ad_ids)
                limits = self.store.rows(
                    f"SELECT * FROM limitsdb.ad_limits WHERE scope_id IN ({scope_marks}) AND ad_id IN ({ad_marks}) AND effective_on<=? AND reported_on<=?",
                    (*scope_ids, *ad_ids, cutoff, cutoff),
                )
            video_segments = self.store.rows(
                f"SELECT * FROM segmentsdb.video_segment_metrics WHERE delivery_id IN ({marks}) AND reported_on<=? ORDER BY delivery_id, reported_on, segment_report_id",
                (*delivery_ids, cutoff),
            )
        evidence_ids = _safe_ids(
            [*scope_ids, *delivery_ids,
             *(r["report_id"] for r in primary), *(r["report_id"] for r in secondary),
             *(r["limit_id"] for r in limits),
             *(r["segment_report_id"] for r in video_segments), *ad_ids]
        )
        return _result(
            True,
            {"case_id": case_id, "scope_count": len(scopes), "delivery_count": len(deliveries),
             "primary_report_count": len(primary), "secondary_report_count": len(secondary),
             "ad_limit_count": len(limits), "video_segment_report_count": len(video_segments),
             "cutoff": cutoff},
            evidence_ids,
            {"scopes": scopes, "deliveries": deliveries, "ads": ads, "primary_reports": primary,
             "secondary_reports": secondary, "ad_limits": limits,
             "video_segment_reports": video_segments,
             "delivery_ids": delivery_ids, "ad_ids": ad_ids, "scope_ids": scope_ids},
        )

    def get_comparisons(self, request, context):
        performance = context.get("query_performance", {}).get("data", {})
        delivery_ids = performance.get("delivery_ids", [])
        rows = []
        if delivery_ids:
            marks = ",".join("?" for _ in delivery_ids)
            rows = self.store.rows(
                f"SELECT * FROM testsdb.ab_tests WHERE delivery_id IN ({marks}) AND reported_on<=? ORDER BY comparison_id,arm_id,delivery_id",
                (*delivery_ids, request["as_of"]),
            )
        comparison_ids = _safe_ids(r["comparison_id"] for r in rows)
        return _result(
            True,
            {"case_id": request["case_id"], "cutoff": request["as_of"],
             "comparison_count": len(comparison_ids), "arm_record_count": len(rows),
             "comparison_ids": comparison_ids},
            comparison_ids,
            {"rows": rows},
        )

    def inspect_creative(self, request, context):
        performance = context.get("query_performance", {}).get("data", {})
        ad_ids = performance.get("ad_ids", [])
        ads = []
        if ad_ids:
            marks = ",".join("?" for _ in ad_ids)
            ads = self.store.rows(f"SELECT * FROM adsdb.ads WHERE ad_id IN ({marks}) ORDER BY ad_id", ad_ids)
        inspected = []
        for ad in ads:
            media = self._inspect_media(ad.get("media_path") or "")
            inspected.append({
                "ad_id": ad["ad_id"], "brand": ad.get("brand"), "ad_source": ad.get("ad_source"),
                "ad_copy": ad.get("ad_copy"), "cta": ad.get("cta"),
                "media_path": ad.get("media_path"), "media": media,
            })
        ocr_count = sum(bool(x["media"].get("ocr_text")) for x in inspected)
        return _result(
            True,
            {"ad_count": len(inspected), "assets_found": sum(bool(x["media"].get("exists")) for x in inspected),
             "assets_with_ocr_text": ocr_count,
             "inspection_mode": "local OCR + metadata" if shutil.which("tesseract") else "metadata only; tesseract unavailable"},
            [x["ad_id"] for x in inspected],
            {"ads": inspected,
             "limitation": "OCR and file metadata do not establish object identity, scene meaning, brand safety, or visual approval."},
        )

    def _inspect_media(self, media_path):
        if not media_path:
            return {"exists": False, "kind": "none", "ocr_text": "", "inspection": "no media path"}
        candidate = (self.dataset / media_path).resolve()
        if self.dataset not in candidate.parents:
            return {"exists": False, "kind": candidate.suffix.lower(), "ocr_text": "", "inspection": "blocked unsafe path"}
        if not candidate.is_file():
            return {"exists": False, "kind": candidate.suffix.lower(), "ocr_text": "", "inspection": "asset missing"}
        stat = candidate.stat()
        key = (str(candidate), stat.st_mtime_ns, stat.st_size)
        if key in _MEDIA_CACHE:
            return dict(_MEDIA_CACHE[key])
        kind = candidate.suffix.lower().lstrip(".")
        text = ""
        inspection = "metadata only"
        tesseract = shutil.which("tesseract")
        if tesseract and kind in {"jpg", "jpeg", "png", "webp"}:
            try:
                proc = subprocess.run(
                    [tesseract, str(candidate), "stdout", "--psm", "11"],
                    capture_output=True, text=True, timeout=2.5, check=False,
                )
                text = re.sub(r"\s+", " ", proc.stdout).strip()[:1200]
                inspection = "image OCR" if proc.returncode == 0 else "image metadata; OCR failed"
            except (OSError, subprocess.TimeoutExpired):
                inspection = "image metadata; OCR unavailable"
        elif tesseract and kind == "mp4" and shutil.which("ffmpeg"):
            try:
                probe = subprocess.run(
                    ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(candidate)],
                    capture_output=True, text=True, timeout=2.5, check=False,
                ) if shutil.which("ffprobe") else None
                duration = float(probe.stdout.strip()) if probe and probe.returncode == 0 and probe.stdout.strip() else 0.0
                sample_times = [round(min(max(duration * 0.4, 0.5), max(duration - 0.5, 0.5)), 2)]
                snippets = []
                for seconds in sample_times:
                    frame = subprocess.run(
                        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", str(seconds), "-i", str(candidate),
                         "-frames:v", "1", "-vf", "scale=1000:-1", "-f", "image2pipe", "-vcodec", "png", "-"],
                        capture_output=True, timeout=3, check=False,
                    )
                    if frame.returncode == 0 and frame.stdout:
                        ocr = subprocess.run(
                            [tesseract, "stdin", "stdout", "--psm", "11"],
                            input=frame.stdout, capture_output=True, timeout=2.5, check=False,
                        )
                        if ocr.returncode == 0:
                            value = re.sub(rb"\s+", b" ", ocr.stdout).decode("utf-8", "replace").strip()
                            if value:
                                snippets.append(f"{seconds:.1f}s: {value}")
                text = " | ".join(snippets)[:1600]
                inspection = "sampled video-frame OCR" if text else "video metadata; no readable overlay text"
            except (OSError, ValueError, subprocess.TimeoutExpired):
                inspection = "video metadata; frame OCR unavailable"
        result = {"exists": True, "kind": kind, "bytes": stat.st_size,
                  "ocr_text": text, "inspection": inspection}
        _MEDIA_CACHE[key] = result
        return dict(result)
