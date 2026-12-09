"""Site adapter exports."""

from oas.infra.site_adapters.base import CatalogMatch, SiteCatalogAdapter
from oas.infra.site_adapters.git_updater import (
    GitUpdaterAdapter,
    PatchPlan,
    ReplaceFileSectionOp,
    UpdateJsonMetaOp,
    UpdateTemplateBlockOp,
)
from oas.infra.site_adapters.live_scraper import scrape_live_catalog, write_catalog_json
from oas.infra.site_adapters.mariadb_catalog import MariaDBCatalogAdapter
from oas.infra.site_adapters.static_catalog import StaticJsonCatalogAdapter

__all__ = [
    "CatalogMatch",
    "GitUpdaterAdapter",
    "MariaDBCatalogAdapter",
    "PatchPlan",
    "ReplaceFileSectionOp",
    "SiteCatalogAdapter",
    "StaticJsonCatalogAdapter",
    "UpdateJsonMetaOp",
    "UpdateTemplateBlockOp",
    "scrape_live_catalog",
    "write_catalog_json",
]
