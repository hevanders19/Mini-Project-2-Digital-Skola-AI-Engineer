from typing import Optional, List, Dict
from sqlalchemy import create_engine, text
from pydantic_settings import BaseSettings, SettingsConfigDict
import pandas as pd
import logging
import math

log = logging.getLogger(__name__)


class DBSettings(BaseSettings):
    database_url: str
    student_name: str

    model_config = SettingsConfigDict(
        env_file=".env", case_sensitive=False, extra="ignore"
    )


settings = DBSettings()
engine = create_engine(settings.database_url)

SCHEMA = "ai_engineer3"
ARTICLES_TABLE = f'"{SCHEMA}".articles_{settings.student_name}'
ATTRITION_TABLE_NAME = f"raw_attrition_{settings.student_name}"
ATTRITION_TABLE = f'"{SCHEMA}".{ATTRITION_TABLE_NAME}'


def init_db():
    """Create tables and indexes if they don't exist."""
    ddl = f"""
    CREATE TABLE IF NOT EXISTS {ARTICLES_TABLE} (
        id           SERIAL PRIMARY KEY,
        title        TEXT NOT NULL,
        url          TEXT UNIQUE NOT NULL,
        source       TEXT NOT NULL,
        content      TEXT,
        published_at TIMESTAMP,
        scraped_at   TIMESTAMP DEFAULT NOW()
    );
    CREATE INDEX IF NOT EXISTS idx_articles_source
        ON {ARTICLES_TABLE}(source);
    CREATE INDEX IF NOT EXISTS idx_articles_published
        ON {ARTICLES_TABLE}(published_at DESC);
    """
    with engine.begin() as conn:
        conn.execute(text(ddl))
    log.info("Database ready. Table: %s", ARTICLES_TABLE)


def save_articles(df: pd.DataFrame) -> int:
    """Insert articles with ON CONFLICT — safe to re-run."""
    if df.empty:
        log.warning("DataFrame kosong, tidak ada yang di-insert.")
        return 0

    inserted = 0
    with engine.begin() as conn:
        for _, row in df.iterrows():
            result = conn.execute(
                text(f"""
                    INSERT INTO {ARTICLES_TABLE}
                        (title, url, source, content, published_at)
                    VALUES
                        (:title, :url, :source, :content, :published_at)
                    ON CONFLICT (url) DO NOTHING
                """),
                {
                    "title": row["title"],
                    "url": row["url"],
                    "source": row["source"],
                    "content": row["content"],
                    "published_at": row["published_at"]
                    if pd.notna(row["published_at"])
                    else None,
                },
            )
            inserted += result.rowcount

    log.info("Insert selesai: %d baru dari %d record.", inserted, len(df))
    return inserted


def count_articles() -> int:
    """Count total articles in DB."""
    with engine.connect() as conn:
        result = conn.execute(text(f"SELECT COUNT(*) FROM {ARTICLES_TABLE}"))
        return result.scalar()


def count_articles_by_source() -> Dict[str, int]:
    """Hitung jumlah artikel per source."""
    with engine.connect() as conn:
        rows = conn.execute(text(
            f"SELECT source, COUNT(*) as cnt FROM {ARTICLES_TABLE}"
            f" GROUP BY source ORDER BY cnt DESC"
        )).mappings().all()
    return {row["source"]: row["cnt"] for row in rows}


def get_articles(
    source: Optional[str] = None,
    title: Optional[str] = None,
    limit: int = 20,
) -> List[Dict]:
    """Cari articles dengan optional filter source dan title."""
    query = f"SELECT * FROM {ARTICLES_TABLE} WHERE 1=1"
    params: dict = {}

    if source:
        query += " AND source = :source"
        params["source"] = source.lower()

    if title:
        query += " AND title ILIKE :title"
        params["title"] = f"%{title}%"

    query += " ORDER BY published_at DESC NULLS LAST LIMIT :limit"
    params["limit"] = limit

    with engine.connect() as conn:
        rows = conn.execute(text(query), params).mappings().all()
    return [dict(r) for r in rows]


def search_articles(
    source: Optional[str] = None,
    title: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    page: int = 1,
    per_page: int = 10,
) -> Dict:
    """TASK 1: Cari articles dengan pagination dan filter opsional."""
    conditions = []
    params: dict = {}

    if source:
        conditions.append("source = :source")
        params["source"] = source.lower()
    if title:
        conditions.append("title ILIKE :title")
        params["title"] = f"%{title}%"
    if date_from:
        conditions.append("published_at::date >= :date_from")
        params["date_from"] = date_from
    if date_to:
        conditions.append("published_at::date <= :date_to")
        params["date_to"] = date_to

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    offset = (page - 1) * per_page

    with engine.connect() as conn:
        count_query = text(f"SELECT COUNT(*) FROM {ARTICLES_TABLE} {where_clause}")
        total_items = conn.execute(count_query, params).scalar() or 0

        data_query = text(f"""
            SELECT * FROM {ARTICLES_TABLE}
            {where_clause}
            ORDER BY published_at DESC NULLS LAST
            LIMIT :limit OFFSET :offset
        """)
        rows = conn.execute(
            data_query, {**params, "limit": per_page, "offset": offset}
        ).mappings().all()

    total_pages = math.ceil(total_items / per_page) if total_items > 0 else 0

    return {
        "data": [dict(r) for r in rows],
        "page": page,
        "per_page": per_page,
        "total_items": total_items,
        "total_pages": total_pages,
    }


def get_article_by_id(article_id: int) -> Optional[Dict]:
    """Get single article by ID. Return None jika tidak ditemukan."""
    with engine.connect() as conn:
        row = conn.execute(
            text(f"SELECT * FROM {ARTICLES_TABLE} WHERE id = :id"),
            {"id": article_id},
        ).mappings().first()
    return dict(row) if row else None


def get_attrition_summary() -> Dict:
    """Overall stats: total karyawan, jumlah & rate attrition."""
    with engine.connect() as conn:
        row = conn.execute(text(f"""
            SELECT 
                COUNT(*) AS total,
                COUNT(*) FILTER (WHERE "Attrition" = 'Yes') AS attrition_yes
            FROM {ATTRITION_TABLE}
        """)).mappings().one()
        total = row["total"]
        attrition_yes = row["attrition_yes"]
    return {
        "total_employees": total,
        "attrition_yes": attrition_yes,
        "attrition_no": total - attrition_yes,
        "attrition_rate": round(attrition_yes / total, 4) if total > 0 else 0.0,
    }


def get_attrition_by_department() -> List[Dict]:
    """Attrition rate + avg income per department."""
    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT
                "Department",
                COUNT(*) AS total,
                COUNT(*) FILTER (WHERE "Attrition" = 'Yes') AS attrition_count,
                ROUND(
                    COUNT(*) FILTER (WHERE "Attrition" = 'Yes')::numeric / COUNT(*), 3
                ) AS attrition_rate,
                ROUND(AVG("MonthlyIncome")::numeric, 2) AS avg_income
            FROM {ATTRITION_TABLE}
            GROUP BY "Department"
            ORDER BY attrition_rate DESC
        """)).mappings().all()
    return [dict(r) for r in rows]


def get_attrition_by_tenure() -> List[Dict]:
    """Attrition by tenure bucket."""
    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT
                CASE
                    WHEN "YearsAtCompany" < 2 THEN '1. new (<2y)'
                    WHEN "YearsAtCompany" < 5 THEN '2. mid (2-5y)'
                    ELSE '3. veteran (5y+)'
                END AS tenure_bucket,
                COUNT(*) AS total,
                COUNT(*) FILTER (WHERE "Attrition" = 'Yes') AS attrition_count,
                ROUND(
                    COUNT(*) FILTER (WHERE "Attrition" = 'Yes')::numeric / COUNT(*), 3
                ) AS attrition_rate
            FROM {ATTRITION_TABLE}
            GROUP BY tenure_bucket
            ORDER BY tenure_bucket
        """)).mappings().all()
    return [dict(r) for r in rows]


def get_attrition_by_overtime() -> List[Dict]:
    """Attrition by overtime status."""
    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT
                "OverTime",
                COUNT(*) AS total,
                COUNT(*) FILTER (WHERE "Attrition" = 'Yes') AS attrition_count,
                ROUND(
                    COUNT(*) FILTER (WHERE "Attrition" = 'Yes')::numeric / COUNT(*), 3
                ) AS attrition_rate
            FROM {ATTRITION_TABLE}
            GROUP BY "OverTime"
            ORDER BY "OverTime"
        """)).mappings().all()
    return [dict(r) for r in rows]


def get_top_earners_by_department(limit_per_dept: int = 5) -> List[Dict]:
    """Top earners per department menggunakan RANK() window function."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(f"""
                SELECT *
                FROM (
                    SELECT
                        "EmployeeNumber",
                        "Department",
                        "JobRole",
                        "MonthlyIncome",
                        "Attrition",
                        RANK() OVER (
                            PARTITION BY "Department"
                            ORDER BY "MonthlyIncome" DESC
                        ) AS income_rank
                    FROM {ATTRITION_TABLE}
                ) ranked
                WHERE income_rank <= :limit_per_dept
                ORDER BY "Department", income_rank
            """),
            {"limit_per_dept": limit_per_dept},
        ).mappings().all()
    return [dict(r) for r in rows]


def get_department_detail(dept_name: str) -> Optional[Dict]:
    """TASK 3: Statistik lengkap dan top 3 earners untuk satu department."""
    stats_query = text(f"""
        SELECT
            MAX("Department") AS actual_dept_name,
            COUNT(*) AS total_employees,
            COUNT(*) FILTER (WHERE "Attrition" = 'Yes') AS attrition_count,
            ROUND(AVG("MonthlyIncome")::numeric, 2) AS avg_income,
            MIN("MonthlyIncome") AS min_income,
            MAX("MonthlyIncome") AS max_income
        FROM {ATTRITION_TABLE}
        WHERE LOWER("Department") = LOWER(:dept_name)
    """)

    top_earners_query = text(f"""
        SELECT * FROM (
            SELECT
                "EmployeeNumber",
                "JobRole",
                "MonthlyIncome",
                RANK() OVER (ORDER BY "MonthlyIncome" DESC) AS rnk
            FROM {ATTRITION_TABLE}
            WHERE LOWER("Department") = LOWER(:dept_name)
        ) ranked
        LIMIT 3
    """)

    with engine.connect() as conn:
        stats = conn.execute(stats_query, {"dept_name": dept_name}).mappings().first()
        if not stats or stats["total_employees"] == 0:
            return None

        top_rows = conn.execute(
            top_earners_query, {"dept_name": dept_name}
        ).mappings().all()

    total_emp = stats["total_employees"]
    attr_count = stats["attrition_count"] or 0
    attr_rate = round(attr_count / total_emp, 4) if total_emp > 0 else 0.0

    return {
        "department": stats["actual_dept_name"] or dept_name,
        "total_employees": total_emp,
        "attrition_count": attr_count,
        "attrition_rate": attr_rate,
        "avg_income": float(stats["avg_income"]),
        "min_income": int(stats["min_income"]),
        "max_income": int(stats["max_income"]),
        "top_earners": [
            {
                "EmployeeNumber": row["EmployeeNumber"],
                "JobRole": row["JobRole"],
                "MonthlyIncome": row["MonthlyIncome"],
            }
            for row in top_rows
        ],
    }


def get_attrition_risk_profile(limit: int = 20) -> List[Dict]:
    """TASK 4: Karyawan dengan indikator risiko attrition tinggi menggunakan CTE."""
    query = text(f"""
        WITH dept_avg AS (
            SELECT "Department",
                   AVG("MonthlyIncome") AS avg_income
            FROM {ATTRITION_TABLE}
            GROUP BY "Department"
        )
        SELECT e.*
        FROM {ATTRITION_TABLE} e
        JOIN dept_avg d ON e."Department" = d."Department"
        WHERE e."OverTime" = 'Yes'
          AND e."YearsAtCompany" < 3
          AND e."MonthlyIncome" < d.avg_income
        LIMIT :limit
    """)
    with engine.connect() as conn:
        rows = conn.execute(query, {"limit": limit}).mappings().all()
    return [dict(r) for r in rows]