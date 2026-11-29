"""One-off Shopify setup: python -m comic_helper.shopify_setup (run in the comic-helper container).

Creates the variant metafield definition comic.lagerposition if it is missing; safe to run again.
"""
from .config import settings
from .shopify import Shopify


def main() -> None:
    s = settings()
    shop = Shopify(s.shopify_shop_domain, s.shopify_admin_token, s.shopify_api_version, s.shopify_location_id,
                   s.shopify_publication_ids, client_id=s.shopify_client_id, client_secret=s.shopify_client_secret)
    print(f"{s.shopify_shop_domain}: Lagerposition-Definition "
          + ("angelegt" if shop.ensure_lagerposition_definition() else "war schon vorhanden"))


if __name__ == "__main__":
    main()
