"""Atomic local task snapshots. The application lifespan owns the writer lease."""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from app.translation.services.pdf_runtime import serialized_pdf

class DocumentBusy(ValueError):
    pass


from app.translation.services.document_state import RUNNING


def atomic_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode='w', encoding='utf8', dir=path.parent,
                                prefix=path.name + '.', suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class TaskRepository:
    def __init__(self, root):
        self.root = Path(root)

    @property
    def index_path(self):
        return self.root / 'documents.json'

    def document_dir(self, doc_id):
        if not doc_id or Path(doc_id).name != doc_id or doc_id in {'.', '..'} or '/' in doc_id or '\\' in doc_id:
            raise ValueError('无效文档 ID')
        return self.root / 'docs' / doc_id

    def read_index(self):
        return json.loads(self.index_path.read_text(encoding='utf8')) if self.index_path.exists() else []

    def save_index(self, docs):
        atomic_json(self.index_path, [m.model_dump() for m in docs])

    def save_result(self, result):
        atomic_json(self.document_dir(result.doc_id) / 'result.json', result.model_dump())

    def save_layout(self, doc_id, blocks):
        atomic_json(self.document_dir(doc_id) / 'layout.json', [b.model_dump() for b in blocks])

    @serialized_pdf
    def valid_published_pages(self, meta, pages=None):
        import fitz
        valid = []
        if not meta.translation_run_id:
            return valid
        for page in meta.completed_pages if pages is None else pages:
            path = self.document_dir(meta.doc_id) / 'runs' / meta.translation_run_id / f'page-{page}.pdf'
            try:
                with fitz.open(path) as document:
                    if not document.needs_pass and len(document) == 1:
                        valid.append(page)
            except Exception:
                continue
        return sorted(set(valid))

    def revision(self, doc_id):
        path = self.document_dir(doc_id) / 'result.json'
        return str(path.stat().st_mtime_ns) if path.exists() else '0'


class WorkspaceLease:
    """OS-released lock: a crashed writer cannot leave a permanent stale PID lock."""
    def __init__(self, root):
        self.path = Path(root) / '.writer.lock'
        self.stream = None

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        stream = self.path.open('a+b')
        try:
            if stream.tell() == 0:
                stream.write(b'0')
                stream.flush()
            stream.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            stream.close()
            raise RuntimeError('DATA_DIR 已被另一后端进程使用；请保持单 worker 部署') from exc
        self.stream = stream

    def release(self):
        if self.stream:
            self.stream.close()
            self.stream = None
