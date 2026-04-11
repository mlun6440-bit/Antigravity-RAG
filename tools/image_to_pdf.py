"""
Tool: image_to_pdf.py
Purpose: Convert one or more image files (JPEG, PNG, TIFF, BMP, WEBP) into a single PDF.
Usage:
    python tools/image_to_pdf.py <image_path> [<image2_path> ...] [--output output.pdf]

Examples:
    python tools/image_to_pdf.py deed.jpg
    python tools/image_to_pdf.py deed.jpg --output bim_saviya_deed.pdf
    python tools/image_to_pdf.py page1.jpg page2.jpg --output multi_page_deed.pdf
"""

import argparse
import sys
from pathlib import Path

try:
    import img2pdf
except ImportError:
    sys.exit("Missing dependency: run  pip install img2pdf Pillow")

from PIL import Image


SUPPORTED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tiff", ".tif", ".bmp", ".webp"}


def validate_images(paths: list[str]) -> list[Path]:
    validated = []
    for p in paths:
        path = Path(p).resolve()
        if not path.exists():
            sys.exit(f"File not found: {path}")
        if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
            sys.exit(
                f"Unsupported file type '{path.suffix}' for {path}. "
                f"Supported: {', '.join(sorted(SUPPORTED_EXTENSIONS))}"
            )
        validated.append(path)
    return validated


def normalise_image(path: Path, tmp_dir: Path) -> Path:
    """
    Ensure image is in a format img2pdf can handle (RGB JPEG).
    Returns the path to use (original or a converted copy).
    """
    img = Image.open(path)

    # img2pdf requires RGB; convert palette / RGBA / greyscale images
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
        out_path = tmp_dir / (path.stem + "_converted.jpg")
        img.save(out_path, format="JPEG", quality=95)
        return out_path

    # PNG → JPEG conversion so img2pdf embeds as JPEG (smaller file)
    if path.suffix.lower() == ".png":
        img = img.convert("RGB")
        out_path = tmp_dir / (path.stem + ".jpg")
        img.save(out_path, format="JPEG", quality=95)
        return out_path

    return path


def images_to_pdf(image_paths: list[str], output_path: str) -> None:
    import tempfile, os

    validated = validate_images(image_paths)
    output = Path(output_path).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        normalised = [normalise_image(p, tmp_dir) for p in validated]

        pdf_bytes = img2pdf.convert([str(p) for p in normalised])
        with open(output, "wb") as f:
            f.write(pdf_bytes)

    size_kb = output.stat().st_size / 1024
    print(f"PDF created: {output}  ({size_kb:.1f} KB, {len(validated)} page(s))")


def main():
    parser = argparse.ArgumentParser(
        description="Convert deed/document images to PDF"
    )
    parser.add_argument(
        "images",
        nargs="+",
        help="Path(s) to image file(s). Multiple images become separate pages.",
    )
    parser.add_argument(
        "--output",
        "-o",
        default=None,
        help="Output PDF path (default: same name as first image with .pdf extension)",
    )
    args = parser.parse_args()

    if args.output is None:
        first = Path(args.images[0])
        args.output = str(first.with_suffix(".pdf"))

    images_to_pdf(args.images, args.output)


if __name__ == "__main__":
    main()
