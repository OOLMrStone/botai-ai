"""Deterministic image enlargement and overlapping strip geometry."""
from io import BytesIO
from PIL import Image
from pipeline.common.helpers.images.safe import SafeImage

STRIPS = 3


OVERLAP = 0.15


TARGET_WIDTH = 2400


MAX_SCALE = 4.0


def enlarged(image: SafeImage) -> SafeImage:
    """The whole photo, enlarged like the strips so small signs stay comparable."""
    with Image.open(BytesIO(image.data)) as source:
        source = source.convert('RGB')
        scale = max(1.0, min(MAX_SCALE, TARGET_WIDTH / source.width))
        if scale > 1:
            source = source.resize((int(source.width * scale), int(source.height * scale)), Image.LANCZOS)
        output = BytesIO()
        source.save(output, format='JPEG', quality=95)
        return SafeImage(output.getvalue())


def strips(image: SafeImage) -> list[SafeImage]:
    """Three overlapping full-width strips; small scans are enlarged up to four times.

    Full width keeps every line whole; the enlargement is what lets the reader see small signs.
    """
    with Image.open(BytesIO(image.data)) as source:
        source = source.convert('RGB')
        width, height = source.size
        scale = max(1.0, min(MAX_SCALE, TARGET_WIDTH / width))
        step = height / STRIPS
        pad = int(step * OVERLAP)
        parts = []
        for index in range(STRIPS):
            top = max(0, int(index * step) - pad)
            bottom = min(height, int((index + 1) * step) + pad)
            part = source.crop((0, top, width, bottom))
            if scale > 1:
                part = part.resize((int(part.width * scale), int(part.height * scale)), Image.LANCZOS)
            output = BytesIO()
            part.save(output, format='JPEG', quality=95)
            parts.append(SafeImage(output.getvalue()))
        return parts

