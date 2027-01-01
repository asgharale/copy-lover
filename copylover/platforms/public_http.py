import re

import httpx

from platforms.base import PlatformError


def fetch_public(client, url, max_bytes, content_prefix, platform, output=None):
    try:
        data = bytearray()
        size, total = 0, None
        # Eitaa may return just the first 4 MiB even without a Range header.
        for _ in range(64):
            options = {"headers": {"Range": f"bytes={size}-"}} if size else {}
            with client.stream("GET", url, follow_redirects=False, **options) as response:
                response.raise_for_status()
                if not response.headers.get("content-type", "").lower().startswith(content_prefix):
                    raise PlatformError(f"Unexpected content from the {platform} public preview.", code=502)
                if response.status_code == 206:
                    span = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("content-range", ""))
                    if not span:
                        raise PlatformError(f"Missing {platform} file range.", code=502)
                    start, end, length = map(int, span.groups())
                    if start != size or not start <= end < length or total not in (None, length):
                        raise PlatformError(f"Inconsistent {platform} file range.", code=502)
                    if length > max_bytes:
                        raise PlatformError(f"{platform} public content exceeds the download limit.", code=413)
                    total = length
                elif size:
                    raise PlatformError(f"{platform} ignored the requested file range.", code=502)
                for block in response.iter_bytes(chunk_size=64 * 1024):
                    size += len(block)
                    if size > max_bytes:
                        raise PlatformError(f"{platform} public content exceeds the download limit.", code=413)
                    if output is None:
                        data.extend(block)
                    else:
                        output.write(block)
                if total is not None and size != end + 1:
                    raise PlatformError(f"Incomplete {platform} file range.", code=502)
                if total is None or size == total:
                    return bytes(data) if output is None else output
        raise PlatformError(f"Too many {platform} file ranges.", code=502)
    except httpx.HTTPStatusError as error:
        retry = error.response.headers.get("retry-after", "")
        raise PlatformError(f"The {platform} public preview request failed.", code=error.response.status_code,
                            retry_after=int(retry) if retry.isdecimal() else None) from None
    except httpx.HTTPError:
        raise PlatformError(f"Could not reach the {platform} public preview.") from None
