"""服务装配（对应 Node server/services.js）。

把存储访问器、业务对象、外部适配器组装成一份 services，由 app.py 创建一次、
路由层通过 ctx.services 注入给每个 handler：handler 用到的每个东西都在这里有名字。
"""
from __future__ import annotations

import time
from functools import partial
from pathlib import Path
from threading import Lock
from types import SimpleNamespace

from paperlib import __version__
from paperlib.adapters import external, metadata
from paperlib.adapters.attachment_text import extract_attachment_text
from paperlib.adapters.llm import LLM
from paperlib.adapters.mineru import MinerU
from paperlib.adapters.pdf import FullText
from paperlib.adapters.sources import Sources
from paperlib.adapters.websearch import WebSearch
from paperlib.domain.endnote import EndNote
from paperlib.domain.figure_crop import preserve_crops
from paperlib.domain.figure_files import cleanup_images
from paperlib.domain.figure_reading import attach_auto_history, auto_reading_history, file_hash, file_stamp, load_location
from paperlib.domain.workstation_locks import task_lock
from paperlib.domain.folders import Folders
from paperlib.domain.translate import Translator
from paperlib.domain.library import Library
from paperlib.legacy import figures
from paperlib.update.service import UpdateService

try:  # 纯函数移植由 T1 交付；先允许缺失，端点实现时会显式依赖
    from shared.pure import boolean_query as bool_query
except Exception:  # noqa: BLE001
    bool_query = None
try:
    from shared.pure.passages import pick_passages
except Exception:  # noqa: BLE001
    pick_passages = None


class Prefs:
    """data/prefs.json：用户可调项（与 Node prefs.js 同语义，带范围保护）。"""

    # 一批最多导入几个 PDF。原来这是设置页可调的 importMaxFiles（默认 20、上限 200），
    # 2026-11 收敛设置页时把这个旋钮去掉了：上限本来就是 200，调到 20 只是让人多点几次
    # 「分批导入」。现在固定 200；prefs.json 里残留的同名键不再读取（也不报错）。
    IMPORT_MAX_FILES = 200

    LIMITS = {
        "chatBodyChars": {"def": 14000, "min": 2000, "max": 60000},
        "chatAttachChars": {"def": 12000, "min": 2000, "max": 80000},
        "chatAttachTotalChars": {"def": 24000, "min": 2000, "max": 200000},
    }

    def __init__(self, store):
        self.store = store

    @property
    def file(self):
        return self.store.data_dir / "prefs.json"

    def read(self):
        return self.store.read_prefs()

    def merge(self, patch):
        return self.store.write_prefs(patch)

    def limit(self, key):
        spec = self.LIMITS.get(key)
        if not spec:
            return 0
        try:
            value = int(float((self.read() or {}).get(key)))
        except (TypeError, ValueError):
            return spec["def"]
        return min(spec["max"], max(spec["min"], int(round(value))))

    def import_max_files(self):
        return self.IMPORT_MAX_FILES


def create_services(config, store):
    started_at = getattr(config, "started_at", 0.0) or time.time()
    fulltext = FullText(store)
    library = Library(store, fulltext)
    folders = Folders(store)
    llm = LLM(config.data_dir)
    mineru = MinerU(config.data_dir)
    websearch = WebSearch(config.data_dir)
    sources = Sources(config.data_dir)
    prefs = Prefs(store)
    external.configure(sources)
    metadata.configure(sources)
    figure_extract_lock = Lock()

    def extract_paper_fulltext(paper):
        if not paper or not (paper.get("pdfFile") or (paper.get("endnote") or {}).get("pdfName")):
            return {"ok": False, "error": "这条文献没有关联 PDF"}
        abs_path = store.original_pdf_path(paper)
        if not abs_path or not Path(abs_path).is_file():
            return {"ok": False, "error": "关联的 PDF 文件不存在"}
        try:
            result = fulltext.extract_from_file(abs_path)
            text = str(result.get("text") or "")
            if len(text.strip()) < 20:
                return {"ok": False, "error": "这个 PDF 里没有可提取的文字（可能是扫描件 / 图片版），需要先做 OCR",
                        "code": "NO_TEXT"}
            saved = fulltext.save(paper.get("id"), text)
            return {"ok": True, "pages": result.get("pages"), "chars": saved["chars"],
                    "preview": text[:400]}
        except NotImplementedError:
            raise
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": "提取失败：" + str(exc)}

    def extract_paper_figures(paper, *, force=False):
        paper_id = paper["id"]
        with figure_extract_lock, task_lock(store, paper_id, "figure-files"):
            existing = store.repo.list_figures(paper_id)
            if not force and any(r.get("figure_type") != "manual" for r in existing):
                return existing
            stamp = file_stamp(store.original_pdf_path(paper))
            if not stamp:
                raise ValueError("原文 PDF 不存在")
            history = auto_reading_history(store, paper, existing, stamp)
            result = figures.extract_pdf_figures(stamp[0], paper_id, store.data_dir)
            attach_auto_history(history, result["figures"])
            digest = None
            # Recheck after hashing. Crops may be added, edited or deleted while rendering.
            while True:
                with store.paper_writes():
                    latest = library.get(paper_id)
                    if (not latest or file_stamp(store.original_pdf_path(latest)) != stamp
                            or latest.get("pdfSha256") != paper.get("pdfSha256")):
                        obsolete = [{"image_path": item["imagePath"]} for item in result["figures"]]
                        break
                    old = store.repo.list_figures(paper_id)
                    manual = [row for row in old if row["figure_type"] == "manual"]
                    if not manual or digest is not None:
                        rows = preserve_crops(manual, result["figures"], digest)
                        store.repo.insert_figures(paper_id, rows, replace=True)
                        retained = {item["imagePath"] for item in rows}
                        # Do not erase the only copy of a crop whose damaged location
                        # cannot establish which PDF it came from.
                        obsolete = [r for r in old if r["image_path"] not in retained
                                    and (r["figure_type"] != "manual" or load_location(r["pdf_location"]).get("pdfHash"))]
                        break
                digest = file_hash(stamp)
        cleanup_images(store, paper_id, obsolete)
        return store.repo.list_figures(paper_id)

    def extract_imported_pdf(paper):
        try:
            extract = extract_paper_fulltext(paper)
        except Exception as exc:  # noqa: BLE001 - 抽取失败时，保留已经入库的原文
            extract = {"ok": False, "error": str(exc)}
        try:
            extract_paper_figures(paper, force=True)
        except Exception as exc:  # noqa: BLE001 - 图表仍可在画廊手动重提
            print("[figures] 自动提取失败：%s" % exc)
        return extract

    def trigger_auto_summary_zh(paper_id):
        # 自动中文总结改为同步调用领域函数（避免 HTTP 自请求），由 T4 实现
        try:
            from paperlib.domain import ai as ai_domain

            paper = library.get(paper_id)
            if not paper or str(paper.get("summaryZh") or "").strip():
                return None
            return ai_domain.summary_zh(services, paper, {"auto": True})
        except NotImplementedError:
            return None
        except Exception as exc:  # noqa: BLE001
            print("[summary-zh] 自动生成异常：" + str(exc))
            return None

    runtime = SimpleNamespace(
        root=config.root,
        data_dir=config.data_dir,
        port=config.port,
        host=config.host,
        app=config.app,
        version=__version__,
        started_at=started_at,
        timing={"bootMs": None},
        on_shutdown=lambda: None,
        config=config,
    )

    services = SimpleNamespace(
        db=store,
        library=library,
        folders=folders,
        prefs=prefs,
        fulltext=fulltext,
        llm=llm,
        mineru=mineru,
        websearch=websearch,
        sources=sources,
        external=external,
        metadata=metadata,
        bool_query=bool_query,
        pick_passages=pick_passages,
        runtime=runtime,
        extract_paper_fulltext=extract_paper_fulltext,
        extract_paper_figures=extract_paper_figures,
        extract_imported_pdf=extract_imported_pdf,
        extract_attachment_text=partial(extract_attachment_text, extract_pdf=fulltext.extract_from_file),
        trigger_auto_summary_zh=trigger_auto_summary_zh,
        update=UpdateService(config.root, config.data_dir),
    )
    services.translator = Translator(services)
    services.endnote = EndNote(services)
    store.external_pdf_path = services.endnote.pdf_path
    library.query_engine.excluded_paper_ids = services.endnote.duplicate_card_ids
    folders.display_papers = library.query_engine.display_papers
    return services
