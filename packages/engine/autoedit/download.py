"""Downloads big files once, with resume. Shared by the speech model and the image generator."""
import os, time, urllib.error, urllib.request


def download(url, dest, log=print, tag="download", tries=6):
    """Fetches `url` into `dest`. An interrupted download continues from dest.part. Prints `<tag> <bytes> <total>` lines."""
    if os.path.exists(dest):
        return dest
    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    part = dest + ".part"
    for attempt in range(1, tries + 1):
        have = os.path.getsize(part) if os.path.exists(part) else 0
        try:
            total = _fetch(url, part, have, log, tag)
            size = os.path.getsize(part)
            if total and size != total:
                raise OSError(f"got {size} of {total} bytes")
            os.replace(part, dest)
            return dest
        except OSError as e:   # URLError, timeouts and resets are all OSError
            if attempt == tries or (isinstance(e, urllib.error.HTTPError) and e.code in (401, 403, 404)):
                raise
            time.sleep(min(30, 2 ** attempt))


def _fetch(url, part, have, log, tag):
    head = {"User-Agent": "autoreel-worker", **({"Range": f"bytes={have}-"} if have else {})}
    try:
        r = urllib.request.urlopen(urllib.request.Request(url, headers=head), timeout=60)
    except urllib.error.HTTPError as e:
        if e.code != 416:
            raise
        # nothing left to send: either the part is complete, or it is not a part of this file
        total = int((e.headers.get("Content-Range") or "/0").split("/")[-1] or 0)
        if total != have:
            os.remove(part)
        return total or -1
    with r:
        if r.status == 200:   # the server sends the whole file
            have = 0
        total = have + int(r.headers.get("Content-Length") or 0)
        log(f"{tag} {have} {total}")
        with open(part, "ab" if have else "wb") as f:
            shown = have
            while buf := r.read(1 << 20):
                f.write(buf); have += len(buf)
                if have - shown >= max(total // 100, 1 << 20):
                    log(f"{tag} {have} {total}"); shown = have
    return total
