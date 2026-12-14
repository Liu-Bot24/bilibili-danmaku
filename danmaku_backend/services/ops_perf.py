"""Cache immutable log parsing and enrich region labels outside HTTP requests."""
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
from pathlib import Path
import fcntl
import hashlib
import json
import logging
import os
import tempfile
import threading
import time
import zipfile
import zlib

log = logging.getLogger(__name__)
_pending=set();_retry_at={};_guard=threading.Lock();_pool=ThreadPoolExecutor(max_workers=2,thread_name_prefix='ops-region')


def _log_signature(path, version):
    stat = path.stat()
    return json.dumps([stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, version]).encode()


def _index_stamp(signature, archive):
    # The ZIP payload has a CRC, but the central directory (including date
    # bounds used to skip blocks) does not. Cover its order and read metadata.
    members = [(m.filename, m.CRC, m.header_offset, m.compress_type, m.flag_bits,
                m.compress_size, m.file_size) for m in archive.infolist()]
    return hashlib.sha256(signature + json.dumps(members, separators=(",", ":")).encode()).hexdigest().encode()


def iter_cached_log(path, allowed_dates, parser, cache_dir, version):
    """Read rotated logs in source order. Each compressed block carries its actual date bounds."""
    path = Path(path)
    if path.name.endswith(".log"):
        yield from parser(path, allowed_dates)
        return

    signature = _log_signature(path, version)
    cache_dir = Path(cache_dir)
    cache_file = cache_dir / (hashlib.sha256(str(path).encode()).hexdigest() + ".zip")
    low, high = (min(allowed_dates), max(allowed_dates)) if allowed_dates else ("", "")
    delivered = 0
    try:
        with zipfile.ZipFile(cache_file) as saved:
            if saved.comment == _index_stamp(signature, saved):
                for member in saved.infolist():
                    first, last, _ = member.filename.split("/")
                    if allowed_dates and (last < low or first > high):
                        continue
                    for row in json.loads(saved.read(member)):
                        if not allowed_dates or row["date"] in allowed_dates:
                            delivered += 1
                            yield row
                return
    except FileNotFoundError:
        pass
    except (OSError, EOFError, ValueError, TypeError, KeyError, RuntimeError, zipfile.BadZipFile, zlib.error):
        log.warning("Invalid parsed log cache; rebuilding %s", cache_file.name)

    temp = writer = None
    try:
        try:
            cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=cache_dir, delete=False) as handle:
                temp = Path(handle.name)
            writer = zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1)
        except OSError:
            log.exception("Unable to open parsed log cache")
        source = iter(parser(path, None))
        block = 0
        while True:
            rows = list(islice(source, 256))
            if not rows:
                break
            if writer is not None:
                dates = [r["date"] for r in rows]
                try:
                    writer.writestr("%s/%s/%d" % (min(dates), max(dates), block),
                                    json.dumps(rows, ensure_ascii=False, separators=(",", ":")))
                except OSError:
                    log.exception("Unable to write parsed log cache")
                    try:
                        writer.close()
                    except OSError:
                        pass
                    writer = None
            block += 1
            for row in rows:
                if not allowed_dates or row["date"] in allowed_dates:
                    # A damaged later block can follow a prefix already delivered.
                    if delivered:
                        delivered -= 1
                    else:
                        yield row
        if writer is not None:
            try:
                writer.comment = _index_stamp(signature, writer)
                writer.close()
                if _log_signature(path, version) == signature:
                    os.replace(temp, cache_file)
                    temp = None
            except OSError:
                log.exception("Unable to publish parsed log cache")
    finally:
        if writer is not None:
            try:
                writer.close()
            except OSError:
                pass
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                log.warning("Unable to remove incomplete parsed log cache %s", temp.name)


def wait_for_regions(timeout):
    """Give region lookups started in this process up to `timeout` seconds to finish."""
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        with _guard:
            if not _pending:return
        time.sleep(0.2)

def schedule_regions(segments,cache_path,read_cache,write_cache,fetch,representative,valid):
    """Bounded requests with per-process retry backoff and atomic cross-worker merge."""
    now=time.monotonic()
    with _guard:
        work=[s for s in segments if s not in _pending and _retry_at.get(s,0)<=now][:max(0,24-len(_pending))]
        _pending.update(work)
    def update(segment):
        try:
            label=fetch(representative(segment))
            if label and valid(label):
                lock_path=Path(cache_path).with_suffix('.merge.lock')
                with lock_path.open('a') as lock:
                    fcntl.flock(lock.fileno(),fcntl.LOCK_EX)
                    cache=read_cache();cache[segment]={'label':label,'updated_at':time.strftime('%Y-%m-%dT%H:%M:%S%z')};write_cache(cache)
        except Exception:log.exception('Background ops region lookup failed')
        finally:
            with _guard:_pending.discard(segment);_retry_at[segment]=time.monotonic()+900
    for segment in work:_pool.submit(update,segment)
