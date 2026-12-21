import httpx

from platforms.base import PlatformError


def fetch_public(client, url, max_bytes, content_prefix, platform, output=None):
    try:
        with client.stream("GET", url, follow_redirects=False) as response:
            response.raise_for_status()
            if not response.headers.get("content-type", "").lower().startswith(content_prefix):
                raise PlatformError(f"Unexpected content from the {platform} public preview.", code=502)
            data = bytearray()
            size = 0
            for block in response.iter_bytes(chunk_size=64 * 1024):
                size += len(block)
                if size > max_bytes:
                    raise PlatformError(f"{platform} public content exceeds the download limit.", code=413)
                if output is None:
                    data.extend(block)
                else:
                    output.write(block)
            return bytes(data) if output is None else output
    except httpx.HTTPStatusError as error:
        retry = error.response.headers.get("retry-after", "")
        raise PlatformError(f"The {platform} public preview request failed.", code=error.response.status_code,
                            retry_after=int(retry) if retry.isdecimal() else None) from None
    except httpx.HTTPError:
        raise PlatformError(f"Could not reach the {platform} public preview.") from None
