import io
import logging
import re
import unicodedata
import uuid
from functools import lru_cache
from pathlib import Path
from typing import Dict, Tuple

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings
from PIL import Image, ImageOps, UnidentifiedImageError

logger = logging.getLogger(__name__)

ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".bmp", ".tiff"}
MAX_UPLOAD_BYTES = 15 * 1024 * 1024  # 15 Mo avant compression WebP


def is_r2_configured() -> bool:
    """Vérifie si les identifiants Cloudflare R2 obligatoires sont renseignés."""
    return all(
        [
            getattr(settings, "R2_ACCESS_KEY_ID", ""),
            getattr(settings, "R2_SECRET_ACCESS_KEY", ""),
            getattr(settings, "R2_BUCKET_NAME", ""),
            getattr(settings, "R2_ENDPOINT", ""),
        ]
    )


def get_r2_status() -> Dict[str, object]:
    configured = is_r2_configured()
    return {
        "r2_configured": configured,
        "storage_mode": "r2" if configured else "local_fallback",
        "bucket_name": getattr(settings, "R2_BUCKET_NAME", "") or "",
        "public_url": getattr(settings, "R2_PUBLIC_URL", "") or "",
        "webp_quality": getattr(settings, "R2_WEBP_QUALITY", 80),
        "max_image_width": getattr(settings, "R2_MAX_IMAGE_WIDTH", 1600),
    }


@lru_cache(maxsize=2)
def _get_s3_client(endpoint: str, access_key: str, secret_key: str):
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="auto",
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
            retries={"max_attempts": 3, "mode": "standard"},
        ),
    )


def get_r2_client():
    return _get_s3_client(
        settings.R2_ENDPOINT,
        settings.R2_ACCESS_KEY_ID,
        settings.R2_SECRET_ACCESS_KEY,
    )


def _strip_accents(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text or "")
    return normalized.encode("ascii", "ignore").decode("ascii")


def sanitize_folder(dossier: str) -> str:
    """
    Nettoie un chemin de dossier virtuel (ex: 'Produits / T-Shirts Été' -> 'produits/t-shirts-ete').
    Empêche toute traversée de répertoire ('..').
    """
    raw = (dossier or "").replace("\\", "/").strip()
    segments = []
    for part in raw.split("/"):
        cleaned = _strip_accents(part).lower().strip()
        cleaned = re.sub(r"[^a-z0-9_-]+", "-", cleaned)
        cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-_")
        if cleaned and cleaned not in (".", ".."):
            segments.append(cleaned[:48])
    return "/".join(segments) if segments else "general"


def sanitize_filename_base(filename: str) -> str:
    """
    Nettoie le nom de fichier d'origine : minuscules, sans espaces ni accents.
    """
    stem = Path(filename or "image").stem
    cleaned = _strip_accents(stem).lower().strip()
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", cleaned)
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-_")
    return (cleaned[:60] or "image")


def build_relative_path(original_filename: str, dossier: str = "general") -> Tuple[str, str]:
    clean_folder = sanitize_folder(dossier)
    clean_base = sanitize_filename_base(original_filename)
    unique_id = uuid.uuid4().hex[:8]
    rel_path = f"{clean_folder}/{clean_base}-{unique_id}.webp"
    return clean_folder, rel_path


def convert_image_to_webp(
    raw_bytes: bytes,
    quality: int | None = None,
    max_width: int | None = None,
) -> bytes:
    """
    Convertit n'importe quelle image valide en WebP optimisé :
    - Corrige l'orientation EXIF
    - Redimensionne si largeur > max_width (défaut 1600px) en conservant le ratio
    - Préserve la transparence si présente
    - Encode en WebP qualité ~80 %
    """
    q = quality if quality is not None else getattr(settings, "R2_WEBP_QUALITY", 80)
    max_w = max_width if max_width is not None else getattr(settings, "R2_MAX_IMAGE_WIDTH", 1600)

    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img = ImageOps.exif_transpose(img)
            has_alpha = img.mode in ("RGBA", "LA") or (
                img.mode == "P" and "transparency" in img.info
            )
            target_mode = "RGBA" if has_alpha else "RGB"
            if img.mode != target_mode:
                img = img.convert(target_mode)

            if max_w > 0 and img.width > max_w:
                ratio = max_w / float(img.width)
                new_height = max(1, int(round(img.height * ratio)))
                img = img.resize((max_w, new_height), Image.Resampling.LANCZOS)

            output = io.BytesIO()
            img.save(output, format="WEBP", quality=q, method=6)
            return output.getvalue()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ValueError(f"Impossible de traiter cette image : {exc}") from exc


def upload_webp_to_r2(
    raw_bytes: bytes,
    original_filename: str,
    dossier: str = "general",
) -> Dict[str, object]:
    """
    Convertit l'image en WebP optimisé, génère un chemin relatif propre et l'uploade sur R2
    avec Content-Type: image/webp (ou fallback local en DEBUG si R2 n'est pas encore renseigné).
    """
    if not raw_bytes:
        raise ValueError("Le fichier envoyé est vide.")
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise ValueError("Image trop lourde (15 Mo maximum avant optimisation).")

    ext = Path(original_filename or "image.webp").suffix.lower()
    if ext and ext not in ALLOWED_IMAGE_EXTENSIONS:
        raise ValueError("Format non supporté (JPG, PNG, WEBP, AVIF, GIF uniquement).")

    webp_bytes = convert_image_to_webp(raw_bytes)
    clean_folder, chemin_relatif = build_relative_path(original_filename, dossier)

    if is_r2_configured():
        try:
            client = get_r2_client()
            client.put_object(
                Bucket=settings.R2_BUCKET_NAME,
                Key=chemin_relatif,
                Body=webp_bytes,
                ContentType="image/webp",
                CacheControl="public, max-age=31536000, immutable",
            )
            storage_mode = "r2"
        except (BotoCoreError, ClientError) as exc:
            logger.exception("Erreur lors de l'upload vers Cloudflare R2 (%s)", chemin_relatif)
            raise RuntimeError(f"Échec de l'envoi vers Cloudflare R2 : {exc}") from exc
    elif settings.DEBUG:
        media_root = Path(settings.MEDIA_ROOT).resolve()
        dest = (media_root / chemin_relatif).resolve()
        if not dest.is_relative_to(media_root):
            raise ValueError("Chemin de destination invalide.")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(webp_bytes)
        storage_mode = "local_fallback"
    else:
        raise RuntimeError(
            "Cloudflare R2 n'est pas configuré dans l'environnement (.env)."
        )

    return {
        "chemin_relatif": chemin_relatif,
        "dossier": clean_folder,
        "taille_octets": len(webp_bytes),
        "type_mime": "image/webp",
        "storage_mode": storage_mode,
    }


def delete_from_r2(chemin_relatif: str) -> bool:
    """
    Supprime le fichier correspondant sur Cloudflare R2 (et nettoie le fallback local si présent).
    """
    key = (chemin_relatif or "").strip().lstrip("/")
    if not key:
        return False

    deleted = False

    if is_r2_configured():
        try:
            client = get_r2_client()
            client.delete_object(Bucket=settings.R2_BUCKET_NAME, Key=key)
            deleted = True
        except (BotoCoreError, ClientError) as exc:
            logger.warning("Erreur suppression Cloudflare R2 pour '%s' : %s", key, exc)

    # Nettoyage éventuel du fichier local fallback en dev
    try:
        media_root = Path(settings.MEDIA_ROOT).resolve()
        local_path = (media_root / key).resolve()
        if local_path.is_relative_to(media_root) and local_path.is_file():
            local_path.unlink(missing_ok=True)
            deleted = True
    except OSError as exc:
        logger.warning("Erreur suppression locale pour '%s' : %s", key, exc)

    return deleted
