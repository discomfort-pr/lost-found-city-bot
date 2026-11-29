import asyncio
import datetime as dt
import math
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Optional, Sequence, TypeVar

from dotenv import load_dotenv
from sqlalchemy import (
    BigInteger, Boolean, DateTime, Float, ForeignKey, Identity, Integer,
    MetaData, Text, cast, column, delete, func, select, text,
)
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

load_dotenv()

SEARCH_RADIUS_KM = 2.0
TIME_WINDOW_HOURS = 2
BROWSE_RADIUS_M = 5000
# Для SRID 4326 сферический радиус PostGIS немного отличается от архивных 6371 км.
# Запас в один метр относится только к предварительному отбору GiST.
SPATIAL_PREFILTER_M = SEARCH_RADIUS_KM * 1000 + 1


def database_url() -> URL:
    configured = os.getenv("DB_URL")
    if configured:
        url = make_url(configured)
        if url.get_backend_name() not in ("postgres", "postgresql"):
            raise ValueError("DB_URL должен указывать на PostgreSQL. Удалите старый SQLite URL из .env.")
        return url.set(drivername="postgresql+asyncpg")
    return URL.create(
        "postgresql+asyncpg",
        username=os.getenv("DB_USER", "postgres"),
        password=os.getenv("DB_PASSWORD"),
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "5432")),
        database=os.getenv("DB_NAME", "lost_found"),
    )


class Base(DeclarativeBase):
    metadata = MetaData(schema="lost_found_bot")


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tg_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    username: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    rating_sum: Mapped[int] = mapped_column(Integer, default=0)
    rating_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)

    @property
    def rating(self) -> float:
        if self.rating_count == 0:
            return 0.0
        return round(self.rating_sum / self.rating_count, 2)


class FoundItem(Base):
    __tablename__ = "found_items"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    finder_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    category: Mapped[str] = mapped_column(Text)
    photo_file_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    no_photo_description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    hidden_detail: Mapped[str] = mapped_column(Text)  # никогда не публикуется
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    found_at: Mapped[dt.datetime] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(Text, default="active")  # active/matched/closed
    channel_message_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)


class LostReport(Base):
    __tablename__ = "lost_reports"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    loser_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    loser: Mapped[User] = relationship(lazy="joined", innerjoin=True)
    category: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    lost_at: Mapped[dt.datetime] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(Text, default="searching")  # searching/matched/closed
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)


class Match(Base):
    __tablename__ = "matches"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    found_item_id: Mapped[int] = mapped_column(ForeignKey("found_items.id"))
    lost_report_id: Mapped[int] = mapped_column(ForeignKey("lost_reports.id"))
    loser_claim_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    finder_confirmed: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    status: Mapped[str] = mapped_column(Text, default="pending")  # pending/confirmed/rejected
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)


engine = create_async_engine(database_url())
async_session = async_sessionmaker(engine, expire_on_commit=False)


async def init_db() -> None:
    ddl = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8-sig")
    async with engine.begin() as conn:
        # Сериализуем создание схемы при одновременном запуске двух процессов.
        await conn.execute(text("SELECT pg_advisory_xact_lock(194837416, 1)"))
        raw = await conn.get_raw_connection()
        # asyncpg умеет выполнять целый SQL-файл в уже открытой транзакции.
        await raw.driver_connection.execute(ddl)


async def get_or_create_user(session: AsyncSession, tg_id: int, username: Optional[str]) -> User:
    # Одновременные первые объявления одного пользователя должны получить общий user_id.
    await session.execute(select(func.pg_advisory_xact_lock(cast(tg_id, BigInteger))))
    result = await session.execute(select(User).where(User.tg_id == tg_id))
    user = result.scalar_one_or_none()
    if user is None:
        user = User(tg_id=tg_id, username=username)
        session.add(user)
        await session.commit()
        await session.refresh(user)
    elif user.username != username:
        user.username = username
        await session.commit()
    return user


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Расстояние между двумя точками на сфере (км)."""
    r = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = (
        math.sin(d_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    )
    return 2 * r * math.asin(math.sqrt(a))


Candidate = TypeVar("Candidate", FoundItem, LostReport)


async def _nearby(
    session: AsyncSession,
    model: type[Candidate],
    status: str,
    time_column,
    when: dt.datetime,
    category: str,
    lat: float,
    lon: float,
) -> Sequence[Candidate]:
    window = dt.timedelta(hours=TIME_WINDOW_HOURS)
    spatial_filter = text(
        "ST_DWithin(location, ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography, "
        ":radius_m, false)"
    )
    query = (
        select(model)
        .where(
            model.category == category,
            model.status == status,
            time_column.between(when - window, when + window),
            spatial_filter,
        )
        .order_by(model.id)
    )
    rows = await session.scalars(query, {"lon": lon, "lat": lat, "radius_m": SPATIAL_PREFILTER_M})
    candidates = []
    for row in rows:
        distance = haversine_km(lat, lon, row.lat, row.lon)
        if distance <= SEARCH_RADIUS_KM:
            candidates.append((distance, row))
    candidates.sort(key=lambda pair: pair[0])
    return [row for _, row in candidates]


async def find_candidates_for_lost_report(
    session: AsyncSession, report: LostReport
) -> Sequence[FoundItem]:
    return await _nearby(
        session, FoundItem, "active", FoundItem.found_at, report.lost_at,
        report.category, report.lat, report.lon,
    )


async def find_candidates_for_found_item(
    session: AsyncSession, item: FoundItem
) -> Sequence[LostReport]:
    return await _nearby(
        session, LostReport, "searching", LostReport.lost_at, item.found_at,
        item.category, item.lat, item.lon,
    )


LISTING_MODELS = {"found": FoundItem, "lost": LostReport}


def nearby_listings(kind: str, lat: float, lon: float):
    model = LISTING_MODELS[kind]
    point = func.ST_GeogFromText(f"SRID=4326;POINT({lon} {lat})")
    location = column("location")
    distance = func.ST_Distance(location, point).label("distance_m")
    return (
        select(model, distance)
        .where(model.status == ("active" if kind == "found" else "searching"),
               func.ST_DWithin(location, point, BROWSE_RADIUS_M))
        .order_by(distance, model.id)
    )


def owned_listings(kind: str, tg_id: int):
    model = LISTING_MODELS[kind]
    owner = FoundItem.finder_id if kind == "found" else LostReport.loser_id
    return select(model).where(owner == select(User.id).where(User.tg_id == tg_id).scalar_subquery())


async def get_owned_listing(session, kind: str, ad_id: int, tg_id: int, *, lock: bool = False):
    model = LISTING_MODELS[kind]
    query = owned_listings(kind, tg_id).where(model.id == ad_id)
    if lock:
        query = query.with_for_update(of=model)
    return await session.scalar(query)


async def delete_listing(session: AsyncSession, ad: FoundItem | LostReport) -> None:
    match_key = Match.found_item_id if isinstance(ad, FoundItem) else Match.lost_report_id
    await session.execute(delete(Match).where(match_key == ad.id))
    await session.delete(ad)


async def import_sqlite(source: Path) -> None:
    """Перенести данные архивной SQLite-базы в пустые таблицы бота."""
    models = (User, FoundItem, LostReport, Match)
    with closing(sqlite3.connect(source.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as archive:
        archive.row_factory = sqlite3.Row
        archive.execute("BEGIN")
        await init_db()
        async with engine.begin() as conn:
            names = ", ".join(model.__table__.fullname for model in models)
            await conn.exec_driver_sql(f"LOCK TABLE {names} IN ACCESS EXCLUSIVE MODE")
            for model in models:
                if await conn.scalar(select(model.id).limit(1)) is not None:
                    raise ValueError("Для импорта нужна пустая схема lost_found_bot.")
            for model in models:
                table = model.__table__
                columns = list(table.columns.keys())
                if model is FoundItem:
                    source_columns = {r["name"] for r in archive.execute("PRAGMA table_info(found_items)")}
                    if "no_photo_description" not in source_columns:
                        columns.remove("no_photo_description")
                rows = archive.execute(
                    f"SELECT {', '.join(columns)} FROM {table.name} ORDER BY id"
                )
                next_id = 1
                while batch := rows.fetchmany(500):
                    values = []
                    for record in batch:
                        row = dict(record)
                        if row.get("category") == "umbrella":
                            row["category"] = "other"
                        for name in ("created_at", "found_at", "lost_at"):
                            if name in row:
                                row[name] = dt.datetime.fromisoformat(row[name])
                        if row.get("finder_confirmed") is not None:
                            row["finder_confirmed"] = bool(row["finder_confirmed"])
                        values.append(row)
                    await conn.execute(table.insert(), values)
                    next_id = max(next_id, int(values[-1]["id"]) + 1)
                await conn.exec_driver_sql(
                    f"ALTER TABLE {table.fullname} ALTER COLUMN id RESTART WITH {next_id}"
                )


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Перенос архивной SQLite-базы в PostgreSQL")
    parser.add_argument("--import-sqlite", type=Path, required=True, metavar="FILE")
    asyncio.run(import_sqlite(parser.parse_args().import_sqlite))
