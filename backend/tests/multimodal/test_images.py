"""Phase 7.2a: uploaded images are decoded once by the four allowed decoders,
limited in pixels, stripped of every piece of metadata, reduced and encoded
again."""

import io
import logging

import pytest
from PIL import Image, PngImagePlugin

from app.multimodal import (
    ImageLimits,
    MediaError,
    MediaRejectedError,
    MediaTooLargeError,
    UnsupportedMediaTypeError,
    sanitize_image,
)
from app.multimodal.formats import Modality
from app.multimodal.validation import MediaLimits

from .samples import sample, wav_bytes

MARKER = "MARKER-GPS-7f1c"


def limits(**values) -> ImageLimits:
    media = MediaLimits(
        modality=Modality.IMAGE,
        formats=frozenset(values.pop("formats", {"png", "jpeg", "webp", "gif"})),
        max_bytes=values.pop("max_bytes", 5_000_000),
    )
    return ImageLimits(
        media=media,
        max_pixels=values.pop("max_pixels", 24_000_000),
        max_side=values.pop("max_side", 1568),
    )


def encode(image: Image.Image, fmt: str, **options) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format=fmt, **options)
    return buffer.getvalue()


def exif_with_markers(orientation: int = 1) -> bytes:
    exif = Image.Exif()
    exif[0x0112] = orientation
    exif[0x010F] = MARKER  # camera make
    exif.get_ifd(0x8825)[2] = (12.0, 34.0, 56.0)  # GPS latitude
    return exif.tobytes()


def reopen(data: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(data))
    image.load()
    return image


@pytest.mark.parametrize(
    ("fmt", "mode", "options", "stored"),
    [
        ("JPEG", "RGB", {}, "jpeg"),
        ("PNG", "RGB", {}, "png"),
        ("PNG", "RGBA", {}, "png"),
        ("WEBP", "RGB", {}, "jpeg"),
        ("WEBP", "RGBA", {"lossless": True}, "png"),
        ("GIF", "P", {}, "png"),
    ],
)
def test_each_format_is_encoded_again(fmt, mode, options, stored):
    source = encode(Image.new(mode, (120, 80)), fmt, **options)
    image = sanitize_image(source, limits())
    assert image.format == stored and image.mime_type == f"image/{stored}"
    assert (image.width, image.height) == (120, 80)
    assert image.source_format == fmt.lower() and image.source_bytes == len(source)
    assert image.data != source
    assert reopen(image.data).format == stored.upper()


def test_every_piece_of_metadata_is_dropped():
    jpeg = encode(
        Image.new("RGB", (64, 48), (200, 30, 30)),
        "JPEG",
        exif=exif_with_markers(),
        icc_profile=b"ICC-" + MARKER.encode(),
        comment=MARKER.encode(),
    )
    meta = PngImagePlugin.PngInfo()
    meta.add_text("Comment", MARKER)
    meta.add_itxt("XML:com.adobe.xmp", f"<x:xmpmeta>{MARKER}</x:xmpmeta>")
    png = encode(Image.new("RGBA", (64, 48)), "PNG", pnginfo=meta, exif=exif_with_markers())
    for source in (jpeg, png):
        assert MARKER.encode() in source
        image = sanitize_image(source, limits())
        assert MARKER.encode() not in image.data
        clean = reopen(image.data)
        assert dict(clean.getexif()) == {}
        assert not {"exif", "icc_profile", "comment", "xmp", "Comment"} & set(clean.info)


def test_the_exif_orientation_is_applied_before_it_is_dropped():
    # Orientation 6: the camera was turned; the stored image is upright.
    source = encode(Image.new("RGB", (400, 300)), "JPEG", exif=exif_with_markers(6))
    image = sanitize_image(source, limits())
    assert (image.width, image.height) == (300, 400)
    assert (image.source_width, image.source_height) == (400, 300)


def test_large_images_are_reduced_and_small_ones_kept():
    big = sanitize_image(encode(Image.new("RGB", (3000, 1500)), "PNG"), limits())
    assert (big.width, big.height) == (1568, 784)
    small = sanitize_image(encode(Image.new("RGB", (10, 10)), "PNG"), limits())
    assert (small.width, small.height) == (10, 10)
    custom = sanitize_image(encode(Image.new("RGB", (1000, 500)), "PNG"), limits(max_side=200))
    assert (custom.width, custom.height) == (200, 100)


def test_a_large_jpeg_is_decoded_at_a_reduced_scale():
    source = encode(Image.new("RGB", (8000, 6000), (9, 9, 9)), "JPEG", quality=40)
    # 48 million pixels, above the limit, but decoded at 1/4 scale.
    image = sanitize_image(source, limits())
    assert (image.width, image.height) == (1568, 1176)
    assert (image.source_width, image.source_height) == (8000, 6000)


def test_decompression_bombs_are_refused():
    bomb = encode(Image.new("1", (10_000, 10_000)), "PNG")  # 100 million pixels
    assert len(bomb) < 50_000
    with pytest.raises(MediaRejectedError) as refused:
        sanitize_image(bomb, limits())
    assert refused.value.code == "image_too_large"


def test_the_pixel_limit_is_configurable():
    source = encode(Image.new("RGB", (100, 100)), "PNG")
    with pytest.raises(MediaRejectedError, match="more than 9999 pixels") as refused:
        sanitize_image(source, limits(max_pixels=9_999))
    assert refused.value.code == "image_too_large"


def test_pillows_own_bomb_warning_is_a_refusal(monkeypatch):
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)
    with pytest.raises(MediaRejectedError) as refused:
        sanitize_image(encode(Image.new("RGB", (40, 40)), "PNG"), limits())
    assert refused.value.code == "image_too_large"


def test_only_the_first_frame_of_an_animation_is_kept():
    frames = [Image.new("RGB", (32, 32), color) for color in ((255, 0, 0), (0, 0, 255))]
    gif = encode(frames[0], "GIF", save_all=True, append_images=frames[1:])
    image = reopen(sanitize_image(gif, limits()).data)
    assert getattr(image, "n_frames", 1) == 1
    red, _, blue = image.convert("RGB").getpixel((5, 5))
    assert red > 200 and blue < 50


@pytest.mark.parametrize(
    "data",
    [
        b"\x89PNG\r\n\x1a\n" + b"\x00" * 200,
        encode(Image.new("RGB", (50, 50)), "JPEG")[:120],
        b"GIF89a" + MARKER.encode() * 5,
        b"RIFF\x24\x00\x00\x00WEBPVP8 " + MARKER.encode(),
    ],
    ids=["png-garbage", "truncated-jpeg", "gif-garbage", "webp-garbage"],
)
def test_undecodable_images_are_refused_without_logging_content(data, caplog):
    with caplog.at_level(logging.DEBUG), pytest.raises(MediaRejectedError) as refused:
        sanitize_image(data, limits())
    assert refused.value.code == "image_unreadable"
    assert MARKER not in caplog.text and MARKER not in str(refused.value)


def test_other_decoders_cannot_be_reached():
    # A TIFF behind a PNG signature is decoded by the PNG decoder only.
    tiff = encode(Image.new("RGB", (8, 8)), "TIFF")
    with pytest.raises(MediaRejectedError):
        sanitize_image(b"\x89PNG\r\n\x1a\n" + tiff, limits())
    for other in (tiff, encode(Image.new("RGB", (8, 8)), "BMP"), sample("pdf"), wav_bytes(0.1)):
        with pytest.raises(UnsupportedMediaTypeError):
            sanitize_image(other, limits())


def test_declared_type_and_extension_must_agree():
    png = encode(Image.new("RGB", (8, 8)), "PNG")
    with pytest.raises(UnsupportedMediaTypeError):
        sanitize_image(png, limits(), content_type="image/jpeg")
    with pytest.raises(UnsupportedMediaTypeError):
        sanitize_image(png, limits(), filename="photo.jpg")
    assert sanitize_image(png, limits(), content_type="image/png", filename="a.PNG").format == "png"


def test_formats_and_size_follow_the_limits():
    with pytest.raises(UnsupportedMediaTypeError):
        sanitize_image(encode(Image.new("RGB", (8, 8)), "GIF"), limits(formats={"png"}))
    with pytest.raises(MediaTooLargeError):
        sanitize_image(encode(Image.new("RGB", (64, 64)), "PNG"), limits(max_bytes=10))
    with pytest.raises(MediaError) as empty:
        sanitize_image(b"", limits())
    assert empty.value.code == "media_empty"
