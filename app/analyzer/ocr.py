"""Локальное распознавание страниц без текстового слоя."""

import asyncio
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

# PDFium не допускает одновременных вызовов из разных потоков.
_lock = threading.Lock()


async def _read(pixels: bytes, width: int, height: int) -> str:
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter

    engine = OcrEngine.try_create_from_language(Language("ru"))
    if engine is None:
        raise RuntimeError("Установите русский языковой пакет OCR Windows")
    writer = DataWriter()
    try:
        writer.write_bytes(pixels)
        image = SoftwareBitmap.create_copy_from_buffer(
            writer.detach_buffer(), BitmapPixelFormat.GRAY8, width, height
        )
        try:
            result = await engine.recognize_async(image)
            return "\n".join(line.text for line in result.lines)
        finally:
            image.close()
    finally:
        writer.close()


def recognize(data: bytes, index: int) -> str:
    import pypdfium2 as pdfium

    with _lock:
        document: Any = pdfium.PdfDocument(data)
        try:
            page = document[index]
            scale = min(3, 3000 / max(page.get_size()))
            bitmap = page.render(scale=scale, grayscale=True)
            pixels = bytes(bitmap.buffer)
            w, h = bitmap.width, bitmap.height
            if bitmap.stride != w:
                pixels = b"".join(pixels[i : i + w] for i in range(0, len(pixels), bitmap.stride))
        finally:
            document.close()
    bundled = os.getenv("RB_BUNDLED_OCR")
    executable = bundled or (shutil.which("tesseract") if os.name != "nt" else None)
    if executable:
        command = [executable, "stdin", "stdout", "-l", "rus+eng"]
        environment = os.environ.copy()
        if bundled:
            command.extend(("--tessdata-dir", str(Path(bundled).with_name("tessdata"))))
        elif original := environment.get("LD_LIBRARY_PATH_ORIG"):
            environment["LD_LIBRARY_PATH"] = original
        else:
            environment.pop("LD_LIBRARY_PATH", None)
        result = subprocess.run(
            command,
            input=f"P5\n{w} {h}\n255\n".encode("ascii") + pixels,
            capture_output=True,
            check=True,
            timeout=45,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env=environment,
        )
        return result.stdout.decode("utf-8").strip()
    if os.name == "nt":
        return asyncio.run(_read(pixels, w, h))
    raise RuntimeError("Установите Tesseract и языковые пакеты rus и eng")
