import os
import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings")
django.setup()

from accounts.models import StaffRole
from store.models import FaqItem, SiteAnnouncement, SiteContent


def run():
    # 1. Accorder cms.manage aux rôles existants disposant déjà de settings.manage ou *
    for role in StaffRole.objects.all():
        perms = list(role.permissions or [])
        if "*" in perms:
            continue
        if "settings.manage" in perms and "cms.manage" not in perms:
            perms.append("cms.manage")
            role.permissions = perms
            role.save(update_fields=["permissions"])

    # 2. Blocs de contenu éditoriaux CMS (Accueil, À propos de nous, Contact, Footer)
    cms_blocks = [
        {
            "key": "manifesto",
            "section": "HOME",
            "title": "WE ARE NOT HERE TO FIT IN.",
            "subtitle": "MANIFESTE ESTLE — ABIDJAN",
            "body": (
                "Chaque silhouette ESTLE est façonnée à Abidjan dans des cotons lourds 540 GSM, "
                "teints en gris minéral et noir obsidienne, rehaussés de détails en or sombre antique (#9A8253)."
            ),
            "cta_label": "LIRE LE MANIFESTE",
            "display_order": 1,
        },
        {
            "key": "about_hero",
            "section": "ABOUT",
            "title": "À Propos de la Maison ESTLE.",
            "subtitle": "HAUTE STREETWEAR & ARCHITECTURE TEXTILE — ABIDJAN, CÔTE D'IVOIRE",
            "body": (
                "Née à Abidjan, la Maison ESTLE redéfinit les codes du streetwear de luxe contemporain. "
                "Entre rigueur architecturale, volumes sculpturaux 500GSM et savoir-faire d'atelier, chaque pièce "
                "est conçue comme un manifeste d'individualité."
            ),
            "cta_label": "DÉCOUVRIR LES COLLECTIONS",
            "display_order": 1,
        },
        {
            "key": "about_story",
            "section": "ABOUT",
            "title": "Notre Histoire & Origines",
            "subtitle": "DE COCODY RIVIERA AU MONDE",
            "body": (
                "Fondée avec la conviction que la création africaine contemporaine appartient aux plus hauts "
                "standards du luxe mondial, ESTLE associe coupes oversize précises, matières denses et expériences "
                "numériques 3D immersives. Nous produisons en séries limitées et numérotées pour préserver "
                "la rareté et l'excellence de chaque vêtement."
            ),
            "cta_label": "",
            "display_order": 2,
        },
        {
            "key": "about_craft",
            "section": "ABOUT",
            "title": "Savoir-Faire & Matières Nobles",
            "subtitle": "COTON LOURD 540 GSM • FINITIONS MAIN",
            "body": (
                "Nos tissus sont sélectionnés pour leur tenue monumentale et leur durabilité : molletons lourds, "
                "toiles techniques déperlantes, cuirs travaillés et finitions métalliques or antique. Chaque couture "
                "est contrôlée individuellement dans notre atelier central d'Abidjan avant expédition."
            ),
            "cta_label": "",
            "display_order": 3,
        },
        {
            "key": "about_values",
            "section": "ABOUT",
            "title": "Nos Piliers : Singularité, Exigence, Proximité",
            "subtitle": "THE ART OF BEING DIFFERENT.",
            "body": (
                "Singularité dans nos silhouettes streetwear et gothiques. Exigence absolue sur les coupes et le "
                "service client (livraison 24h Abidjan, échanges 14 jours, showroom privé). Proximité avec notre "
                "communauté locale et notre diaspora en Europe et en Amérique du Nord."
            ),
            "cta_label": "VISITER LE SHOWROOM",
            "display_order": 4,
        },
        {
            "key": "contact_hero",
            "section": "CONTACT",
            "title": "Conciergerie & Showroom Privé",
            "subtitle": "ABIDJAN — COCODY RIVIERA",
            "body": (
                "Notre équipe conciergerie répond à toutes vos demandes : suivi de commande, essayage privé au showroom, "
                "pièces sur-mesure et collaborations presse."
            ),
            "cta_label": "",
            "display_order": 1,
        },
        {
            "key": "footer_tagline",
            "section": "FOOTER",
            "title": "We are not here to fit in.",
            "subtitle": "MAISON ESTLE — ABIDJAN",
            "body": "We are not here to fit in. Nous sculptons l'obscurité avec la rigueur du tailoring contemporain.",
            "cta_label": "",
            "display_order": 1,
        },
    ]

    for blk in cms_blocks:
        SiteContent.objects.update_or_create(key=blk["key"], defaults=blk)

    # 3. Annonces & Ruban Défilant par défaut (si vide)
    if not SiteAnnouncement.objects.exists():
        SiteAnnouncement.objects.create(
            title="NOUVEAU DROP",
            message="Collections STREETWEAR & GOTHIQUE disponibles en studio 3D interactif — Découvrez les silhouettes.",
            link_url="/collections",
            link_label="EXPLORER",
            display_style=SiteAnnouncement.StyleChoices.MARQUEE,
            theme_color=SiteAnnouncement.ThemeChoices.OBSIDIAN,
            placement=SiteAnnouncement.PlacementChoices.GLOBAL,
            display_order=1,
            is_active=True,
        )
        SiteAnnouncement.objects.create(
            title="PRIVILÈGE −10%",
            message="Utilisez le code promo ESTLE10 au checkout pour bénéficier de 10% de remise immédiate.",
            link_url="/shop",
            link_label="VOIR LE SHOP",
            display_style=SiteAnnouncement.StyleChoices.MARQUEE,
            theme_color=SiteAnnouncement.ThemeChoices.PINE,
            placement=SiteAnnouncement.PlacementChoices.GLOBAL,
            display_order=2,
            is_active=True,
        )
        SiteAnnouncement.objects.create(
            title="EXPÉDITION 24H",
            message="Livraison coursier privé offerte à Abidjan dès 180 000 FCFA • Paiement Wave CI & Orange Money.",
            link_url="/shipping-returns",
            link_label="DÉTAILS",
            display_style=SiteAnnouncement.StyleChoices.MARQUEE,
            theme_color=SiteAnnouncement.ThemeChoices.OBSIDIAN,
            placement=SiteAnnouncement.PlacementChoices.GLOBAL,
            display_order=3,
            is_active=True,
        )

    # 4. FAQ Contact par défaut (si vide)
    if not FaqItem.objects.exists():
        default_faqs = [
            {
                "category": "LIVRAISON",
                "question": "Quels sont les délais de livraison à Abidjan et à l'international ?",
                "answer": (
                    "La livraison Express à Abidjan (Cocody, Plateau, Marcory, Zone 4, Yopougon, Abobo...) est "
                    "effectuée en 2h à 24h (offerte dès 180 000 FCFA). Pour l'intérieur de la Côte d'Ivoire et "
                    "l'international (Europe, USA, Afrique de l'Ouest), nous expédions sous 48h à 5 jours ouvrés."
                ),
                "display_order": 1,
            },
            {
                "category": "PAIEMENT",
                "question": "Quels moyens de paiement acceptez-vous ?",
                "answer": (
                    "Toutes nos pièces peuvent être consultées en FCFA, EUR ou USD et réglées en FCFA via Wave CI, "
                    "Orange Money, MTN MoMo ou carte bancaire sécurisée."
                ),
                "display_order": 2,
            },
            {
                "category": "SHOWROOM",
                "question": "Puis-je essayer une pièce au showroom ou échanger ma taille ?",
                "answer": (
                    "Oui. Vous pouvez réserver un créneau privé au showroom ESTLE à Cocody Riviera via le formulaire "
                    "de contact. Vous disposez également de 14 jours après réception pour effectuer un échange de taille."
                ),
                "display_order": 3,
            },
        ]
        for f in default_faqs:
            FaqItem.objects.create(**f)

    print(
        f"CMS SEED OK: blocks={SiteContent.objects.count()}, "
        f"announcements={SiteAnnouncement.objects.count()}, faqs={FaqItem.objects.count()}"
    )


if __name__ == "__main__":
    run()
