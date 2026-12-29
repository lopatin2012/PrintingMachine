# crud/product.py

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from crud.base import BaseCRUD
from models import Product
from schemas import ProductCreate, ProductUpdate


class ProductCRUD(BaseCRUD[Product, ProductCreate, ProductUpdate]):
    """CRUD для продукта"""

    def __init__(self):
        super().__init__(Product)

    async def get_by_article(self, db: AsyncSession, article: str) -> Product | None:
        """Получить продукт по артикулу"""
        result = await db.execute(
            select(self.model)
            .where(func.lower(self.model.article) == func.lower(article))
        )

        return result.scalar_one_or_none()

    async def get_by_gtin(self, db: AsyncSession, gtin: str) -> Product | None:
        """Получить продукт по GTIN"""
        result = await db.execute(
            select(self.model)
            .where(func.lower(self.model.gtin) == func.lower(gtin))
        )

        return result.scalar_one_or_none()

    async def get_by_gtin_unit(self, db: AsyncSession, gtin_unit: str) -> Product | None:
        """Получить продукт по GTIN единицы продукции"""
        result = await db.execute(
            select(self.model)
            .where(func.lower(self.model.gtin_unit) == func.lower(gtin_unit))
        )

        return result.scalar_one_or_none()

    async def get_by_external_uuid(self, db: AsyncSession, external_uuid: str) -> Product | None:
        """Получить продукт по UUID во внешнем сервисе кодов"""
        result = await db.execute(
            select(self.model)
            .where(self.model.external_uuid == external_uuid)
        )

        return result.scalar_one_or_none()
