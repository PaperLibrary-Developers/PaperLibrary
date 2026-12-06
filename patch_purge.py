# -*- coding: utf-8 -*-
import io
import sys

LF = chr(10)
CRLF = chr(13) + chr(10)


def patch(path, pairs):
    raw = io.open(path, "rb").read().decode("utf-8")
    crlf = CRLF in raw
    src = raw.replace(CRLF, LF)
    for old, new in pairs:
        if src.count(old) != 1:
            print("FAIL %s: %d %r" % (path, src.count(old), old[:70]))
            sys.exit(1)
        src = src.replace(old, new)
    io.open(path, "wb").write((src.replace(LF, CRLF) if crlf else src).encode("utf-8"))
    print("patched", path)


patch("paperlib/domain/repository.py", [
    ('import os\n', 'import os\nimport shutil\nfrom pathlib import Path\n'),

    ('from paperlib.util import (\n',
     'from shared.pure.text import safe_path_join\n'
     'from paperlib.util import (\n'),

    ('                    except OSError:\n'
     '                        pass\n'
     '            return True\n',

     '                    except OSError:\n'
     '                        pass\n'
     '            self._purge_paper_files(paper)\n'
     '            return True\n'
     '\n'
     '    def _purge_paper_files(self, paper):\n'
     '        """删掉这条文献独占的磁盘文件：附件、图表原图、译文。\n'
     '\n'
     '        这三样都按文献 id 落在自己的目录/文件名前缀下（attachments/<id>-xxx、\n'
     '        images/<id>/、article/TranslatedPDF/<id>/），删除卡片时一并清掉，否则\n'
     '        「永久删除」只删了数据库行，磁盘上的 SI 与译文会一直留着占空间。\n'
     '        """\n'
     '        paper_id = str(paper.get("id") or "")\n'
     '        if not paper_id:\n'
     '            return\n'
     '        data_dir = Path(self.data_dir)\n'
     '        for att in paper.get("attachments") or []:\n'
     '            name = str((att or {}).get("file") or "")\n'
     '            if not name:\n'
     '                continue\n'
     '            target = safe_path_join(data_dir / "article" / "attachments", name)\n'
     '            if target and os.path.isfile(target):\n'
     '                try:\n'
     '                    os.unlink(target)\n'
     '                except OSError:\n'
     '                    pass\n'
     '            # 附件正文缓存的键是 att-<文件名>，不删就留成永远读不到的孤儿\n'
     '            try:\n'
     '                self.delete_text("att-" + name)\n'
     '            except Exception:  # noqa: BLE001\n'
     '                pass\n'
     '        for parts in (("images", paper_id), ("article", "TranslatedPDF", paper_id)):\n'
     '            try:\n'
     '                shutil.rmtree(data_dir.joinpath(*parts), ignore_errors=True)\n'
     '            except OSError:\n'
     '                pass\n'),
])

patch("test/test_files.py", [
    ('    def test_delete_paper_purges_attachments_figures_and_translation(self):\n', ''),

    ('    def test_upload_lists_extracts_and_removes(self):\n',
     '    def test_delete_paper_purges_attachments_figures_and_translation(self):\n'
     '        # 「永久删除」要把磁盘上的 SI、图表原图、译文一起清掉（不只删数据库行）\n'
     '        ctx = self._upload_attachment()\n'
     '        record = ctx.payload["attachment"]\n'
     '        pid = self.paper["id"]\n'
     '        image_dir = Path(self.tmp) / "images" / pid\n'
     '        image_dir.mkdir(parents=True, exist_ok=True)\n'
     '        (image_dir / "fig-1.png").write_bytes(b"png")\n'
     '        trans_dir = Path(self.tmp) / "article" / "TranslatedPDF" / pid\n'
     '        trans_dir.mkdir(parents=True, exist_ok=True)\n'
     '        (trans_dir / "[中文] 译文.pdf").write_bytes(b"%PDF-1.4")\n'
     '\n'
     '        self.assertTrue(self.services.library.remove(pid))\n'
     '        self.assertFalse(os.path.exists(self.store.path_for_attachment(record["file"])))\n'
     '        self.assertFalse(self.services.fulltext.has_attachment_text(pid, record["file"]))\n'
     '        self.assertFalse(image_dir.exists())\n'
     '        self.assertFalse(trans_dir.exists())\n'
     '\n'
     '    def test_upload_lists_extracts_and_removes(self):\n'),
])