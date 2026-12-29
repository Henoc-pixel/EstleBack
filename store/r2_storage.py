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
MAX_GLB_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 Mo max pour les modèles 3D .glb

# Les 10 modèles 3D par défaut stockés dans le projet (frontestle/public/models/) — PROTÉGÉS, JAMAIS SUPPRIMABLES
DEFAULT_HERO_GLB_URL = "/models/estle-samurai.glb"
DEFAULT_HERO_GLB_SLOTS = [
    {"slot": 1, "key": "default-streetwear-1", "label": "Défaut #01 — Streetwear (Gauche 1)", "side": "left", "collection_slug": "streetwear", "url": "/models/streetwear-1.glb?v=4", "protected": True},
    {"slot": 2, "key": "default-gothique-1", "label": "Défaut #02 — Gothique (Droite 1)", "side": "right", "collection_slug": "gothique", "url": "/models/gothique-1.glb?v=3", "protected": True},
    {"slot": 3, "key": "default-streetwear-2", "label": "Défaut #03 — Streetwear (Gauche 2)", "side": "left", "collection_slug": "streetwear", "url": "/models/streetwear-2.glb?v=3", "protected": True},
    {"slot": 4, "key": "default-gothique-2", "label": "Défaut #04 — Gothique (Droite 2)", "side": "right", "collection_slug": "gothique", "url": "/models/gothique-2.glb?v=2", "protected": True},
    {"slot": 5, "key": "default-streetwear-3", "label": "Défaut #05 — Streetwear (Gauche 3)", "side": "left", "collection_slug": "streetwear", "url": "/models/streetwear-3.glb?v=2", "protected": True},
    {"slot": 6, "key": "default-gothique-3", "label": "Défaut #06 — Gothique (Droite 3)", "side": "right", "collection_slug": "gothique", "url": "/models/gothique-3.glb?v=2", "protected": True},
    {"slot": 7, "key": "default-streetwear-4", "label": "Défaut #07 — Streetwear (Gauche 4)", "side": "left", "collection_slug": "streetwear", "url": "/models/streetwear-4.glb?v=3", "protected": True},
    {"slot": 8, "key": "default-gothique-4", "label": "Défaut #08 — Gothique (Droite 4)", "side": "right", "collection_slug": "gothique", "url": "/models/gothique-4.glb?v=2", "protected": True},
    {"slot": 9, "key": "default-streetwear-5", "label": "Défaut #09 — Streetwear (Gauche 5)", "side": "left", "collection_slug": "streetwear", "url": "/models/streetwear-5.glb?v=2", "protected": True},
    {"slot": 10, "key": "default-gothique-5", "label": "Défaut #10 — Gothique (Droite 5)", "side": "right", "collection_slug": "gothique", "url": "/models/gothique-5.glb?v=2", "protected": True},
]


def is_protected_default_glb(url: str) -> bool:
    """Retourne True si l'URL pointe vers un modèle 3D par défaut du projet (/models/...)."""
    clean = (url or "").strip()
    if not clean:
        return True
    if clean.startswith("/models/") or clean.startswith("models/"):
        return True
    return any(slot["url"] == clean for slot in DEFAULT_HERO_GLB_SLOTS)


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
        "storage_mode": "r2" if configured else "unconfigured",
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

    if not is_r2_configured():
        raise RuntimeError(
            "Cloudflare R2 n'est pas configuré dans l'environnement (.env). Le stockage local des images est désactivé."
        )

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


def upload_glb_to_r2(
    raw_bytes: bytes,
    original_filename: str,
    dossier: str = "models/custom",
) -> Dict[str, object]:
    """
    Valide un fichier 3D .glb binaire et l'uploade exclusivement sur Cloudflare R2.
    Aucun stockage local n'est effectué pour les modèles personnalisés afin de ne pas alourdir le projet.
    """
    if not raw_bytes:
        raise ValueError("Le fichier 3D envoyé est vide.")
    if len(raw_bytes) > MAX_GLB_UPLOAD_BYTES:
        raise ValueError("Modèle 3D trop lourd (25 Mo maximum).")

    ext = Path(original_filename or "model.glb").suffix.lower()
    if ext != ".glb":
        raise ValueError("Format 3D non supporté (.glb binaire uniquement).")
    if len(raw_bytes) < 12 or raw_bytes[:4] != b"glTF":
        raise ValueError("Le fichier envoyé n'est pas un fichier .glb binaire valide.")

    if not is_r2_configured():
        raise RuntimeError(
            "Cloudflare R2 n'est pas configuré dans l'environnement (.env). L'import de modèles 3D personnalisés nécessite R2."
        )

    clean_folder = sanitize_folder(dossier)
    clean_base = sanitize_filename_base(original_filename or "figurine")
    unique_id = uuid.uuid4().hex[:10]
    filename = f"{clean_base}-{unique_id}.glb"
    chemin_relatif = f"{clean_folder}/{filename}"

    try:
        client = get_r2_client()
        client.put_object(
            Bucket=settings.R2_BUCKET_NAME,
            Key=chemin_relatif,
            Body=raw_bytes,
            ContentType="model/gltf-binary",
            CacheControl="public, max-age=31536000, immutable",
        )
    except (BotoCoreError, ClientError) as exc:
        logger.exception("Erreur lors de l'upload .glb vers Cloudflare R2 (%s)", chemin_relatif)
        raise RuntimeError(f"Échec de l'envoi du modèle 3D vers Cloudflare R2 : {exc}") from exc

    public_base = (getattr(settings, "R2_PUBLIC_URL", "") or "").strip().rstrip("/")
    if not public_base:
        raise RuntimeError("R2_PUBLIC_URL n'est pas défini dans l'environnement (.env).")

    return {
        "url": f"{public_base}/{chemin_relatif}",
        "chemin_relatif": chemin_relatif,
        "filename": filename,
        "taille_octets": len(raw_bytes),
        "storage_mode": "r2",
    }


def extract_custom_glb_r2_key(url: str) -> str | None:
    """Extrait la clé R2 d'un modèle .glb personnalisé si l'URL pointe vers R2."""
    clean = (url or "").strip()
    if not clean or is_protected_default_glb(clean):
        return None

    public_base = (getattr(settings, "R2_PUBLIC_URL", "") or "").strip().rstrip("/")
    if public_base and clean.startswith(f"{public_base}/"):
        rel = clean[len(public_base) + 1 :].split("?", 1)[0].lstrip("/")
        if rel.endswith(".glb") and rel.startswith("models/"):
            return rel
    return None


def delete_custom_glb_url(url: str) -> bool:
    """
    Supprime obligatoirement un modèle 3D personnalisé (.glb) de Cloudflare R2 (ou ancien fichier local /media/models/).
    Refuse catégoriquement toute suppression des 10 modèles par défaut protégés (/models/...).
    """
    clean = (url or "").strip()
    if not clean or is_protected_default_glb(clean):
        return False

    deleted = False
    r2_key = extract_custom_glb_r2_key(clean)
    if r2_key and is_r2_configured():
        try:
            client = get_r2_client()
            client.delete_object(Bucket=settings.R2_BUCKET_NAME, Key=r2_key)
            deleted = True
            logger.info("Modèle 3D personnalisé supprimé de Cloudflare R2 : %s", r2_key)
        except (BotoCoreError, ClientError) as exc:
            logger.warning("Impossible de supprimer le .glb R2 '%s' : %s", r2_key, exc)

    # Nettoyage d'éventuels anciens fichiers locaux /media/models/...
    if "/media/models/" in clean:
        try:
            filename = clean.split("/media/models/", 1)[1].split("?", 1)[0].lstrip("/")
            if filename.endswith(".glb"):
                media_models = (Path(settings.MEDIA_ROOT) / "models").resolve()
                target = (media_models / filename).resolve()
                if target.is_relative_to(media_models) and target.is_file():
                    target.unlink(missing_ok=True)
                    deleted = True
                    logger.info("Ancien modèle 3D local supprimé : %s", target)
        except OSError as exc:
            logger.warning("Impossible de supprimer l'ancien .glb local '%s' : %s", clean, exc)

    return deleted
