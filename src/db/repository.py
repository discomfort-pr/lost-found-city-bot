
import os
import asyncpg


class Database:
    """Класс для взаимодействия с PostgreSQL."""

    def __init__(self):
        self.pool = None

    async def connect(self):
        self.pool = await asyncpg.create_pool(
            host=os.getenv("DB_HOST", "localhost"),
            port=int(os.getenv("DB_PORT", "5432")),
            database=os.getenv("DB_NAME", "lost_found"),
            user=os.getenv("DB_USER", "postgres"),
            password=os.getenv("DB_PASSWORD"),
            min_size=1,
            max_size=10
        )

        print("Подключение к PostgreSQL установлено.")

    async def close(self):
        if self.pool is not None:
            await self.pool.close()
            self.pool = None

    async def register_user(self, telegram_id, username):
        async with self.pool.acquire() as connection:
            return await connection.fetchrow(
                """
                INSERT INTO users (telegram_id, username)
                VALUES ($1, $2)
                ON CONFLICT (telegram_id)
                DO UPDATE SET username = EXCLUDED.username
                RETURNING id, telegram_id, username
                """,
                telegram_id,
                username
            )

    async def get_user(self, telegram_id):
        async with self.pool.acquire() as connection:
            return await connection.fetchrow(
                """
                SELECT id, telegram_id, username, created_at
                FROM users
                WHERE telegram_id = $1
                """,
                telegram_id
            )

    async def get_categories(self):
        async with self.pool.acquire() as connection:
            return await connection.fetch(
                """
                SELECT id, name
                FROM categories
                ORDER BY id
                """
            )

    async def create_report(
        self,
        telegram_id,
        category_id,
        report_type,
        title,
        description,
        event_date,
        latitude,
        longitude,
        address=None
    ):
        if report_type not in ("lost", "found"):
            raise ValueError("Недопустимый тип объявления.")

        async with self.pool.acquire() as connection:
            async with connection.transaction():

                user = await connection.fetchrow(
                    """
                    SELECT id FROM users
                    WHERE telegram_id = $1
                    """,
                    telegram_id
                )

                if user is None:
                    raise ValueError("Пользователь не зарегистрирован.")

                category = await connection.fetchrow(
                    """
                    SELECT id FROM categories
                    WHERE id = $1
                    """,
                    category_id
                )

                if category is None:
                    raise ValueError("Категория не найдена.")

                return await connection.fetchrow(
                    """
                    INSERT INTO reports (
                        user_id,
                        category_id,
                        report_type,
                        title,
                        description,
                        event_date,
                        location,
                        address
                    )
                    VALUES (
                        $1, $2, $3, $4, $5, $6,
                        ST_SetSRID(
                            ST_MakePoint($7, $8), 4326
                        )::geography,
                        $9
                    )
                    RETURNING id, title, report_type, created_at
                    """,
                    user["id"],
                    category_id,
                    report_type,
                    title,
                    description,
                    event_date,
                    longitude,
                    latitude,
                    address
                )

    async def search_reports(
        self,
        telegram_id,
        category_id,
        report_type,
        latitude,
        longitude,
        radius_meters=2000,
        date_from=None,
        date_to=None,
        limit=20
    ):
        """
        Поиск объявлений противоположного типа.

        Если пользователь потерял вещь, ищем найденные.
        Если пользователь нашёл вещь, ищем потерянные.
        """

        if report_type not in ("lost", "found"):
            raise ValueError("Недопустимый тип поиска.")

        if not 100 <= radius_meters <= 50000:
            raise ValueError("Недопустимый радиус поиска.")

        if date_from and date_to and date_from > date_to:
            raise ValueError("Некорректный временной интервал.")

        target_type = "found" if report_type == "lost" else "lost"

        async with self.pool.acquire() as connection:
            return await connection.fetch(
                """
                SELECT
                    r.id,
                    r.title,
                    r.description,
                    r.report_type,
                    r.event_date,
                    r.address,
                    c.name AS category,
                    u.username,
                    ST_Distance(
                        r.location,
                        ST_SetSRID(
                            ST_MakePoint($4, $5), 4326
                        )::geography
                    ) AS distance_meters
                FROM reports AS r

                JOIN categories AS c
                    ON c.id = r.category_id

                JOIN users AS u
                    ON u.id = r.user_id

                WHERE r.status = 'active'
                    AND r.category_id = $1
                    AND r.report_type = $2
                    AND r.user_id != (
                        SELECT id FROM users
                        WHERE telegram_id = $3
                    )

                    AND ST_DWithin(
                        r.location,
                        ST_SetSRID(
                            ST_MakePoint($4, $5), 4326
                        )::geography,
                        $6
                    )

                    AND ($7::timestamptz IS NULL
                        OR r.event_date >= $7)

                    AND ($8::timestamptz IS NULL
                        OR r.event_date <= $8)

                ORDER BY distance_meters ASC

                LIMIT $9
                """,
                category_id,
                target_type,
                telegram_id,
                longitude,
                latitude,
                radius_meters,
                date_from,
                date_to,
                limit
            )
