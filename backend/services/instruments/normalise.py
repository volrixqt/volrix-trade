from __future__ import annotations

import gzip
import shutil
import tempfile
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import duckdb

from core.catalog.instruments import INSTRUMENT_COLUMNS, INSTRUMENTS_FILE, SYMBOL_COLUMNS

FYERS_FILES = {
    "NSE_CM": ("NSE_EQ", "NSE_INDEX"),
    "NSE_FO": ("NSE_FO", None),
    "BSE_CM": ("BSE_EQ", "BSE_INDEX"),
    "BSE_FO": ("BSE_FO", None),
    "MCX_COM": ("MCX_FO", "MCX_INDEX"),
}

FYERS_COLUMNS = [
    "fytoken",
    "description",
    "instrument_type",
    "lot_size",
    "tick_size",
    "isin",
    "trading_session",
    "last_update",
    "expiry",
    "symbol",
    "exchange",
    "segment",
    "exchange_token",
    "underlying",
    "underlying_token",
    "strike",
    "option_type",
    "underlying_fytoken",
    "reserved_1",
    "reserved_2",
    "reserved_3",
]

MCX_MULTIPLIER = {
    "kite": "1",
    "fyers": "1",
    "angelone": "i.lot_size",
    "fivepaisa": "1",
    "pocketful": "NULL",
    "upstox": "NULL",
    "arrow": "NULL",
    "nubra": "NULL",
    "kotak": "i.lot_size",
}
FREEZE_CHECKED = ("fivepaisa", "upstox")

ARROW_SEGMENTS = {
    "NSECM": ("NSE_EQ", "NSE"),
    "NSEFO": ("NSE_FO", "NFO"),
    "BSECM": ("BSE_EQ", "BSE"),
    "BSEFO": ("BSE_FO", "BFO"),
    "MCXFO": ("MCX_FO", "MCXFO"),
    "NSEIDX": ("NSE_INDEX", "INDEX"),
    "BSEIDX": ("BSE_INDEX", "INDEX"),
    "MCXIDX": ("MCX_INDEX", "INDEX"),
}

MAX_ZIP_MEMBERS = 64
MAX_ZIP_MEMBER_BYTES = 256 * 1024 * 1024
POCKETFUL_FILES = {
    "NSE": "NSE_EQ",
    "BSE": "BSE_EQ",
    "NFO": "NSE_FO",
    "BFO": "BSE_FO",
    "MCX": "MCX_FO",
}

NUBRA_EXCHANGES = ("NSE", "BSE", "MCX")
NUBRA_MAX_FILE = 256 << 20
NUBRA_ROW = (
    "STRUCT(ref_id VARCHAR, token VARCHAR, stock_name VARCHAR, lot_size VARCHAR, expiry VARCHAR, "
    "exchange VARCHAR, derivative_type VARCHAR)[]"
)

KOTAK_FILES = {
    "nse_cm": "NSE_EQ",
    "bse_cm": "BSE_EQ",
    "nse_fo": "NSE_FO",
    "bse_fo": "BSE_FO",
    "mcx_fo": "MCX_FO",
}
KOTAK_EXPIRY_OFFSET = {"nse_fo": 315511200}

_NORM = "upper(regexp_replace({}, '[^A-Za-z0-9]', '', 'g'))"


def norm(expr: str) -> str:
    return _NORM.format(expr)


def lit(path: Path | str) -> str:
    return "'" + str(path).replace("'", "''") + "'"


def compression(path: Path) -> str:
    return "gzip" if path.suffix == ".gz" else "none"


@dataclass
class BuildStats:
    rows: int
    source_rows: int
    mismatches: int = 0


def connect(temp_dir: Path | None = None, memory_limit: str = "1GB", threads: int = 2):
    con = duckdb.connect(config={"memory_limit": memory_limit, "threads": threads})
    if temp_dir is not None:
        temp_dir.mkdir(parents=True, exist_ok=True)
        run(con, f"SET temp_directory = {lit(temp_dir)}")
    return con


def copy_parquet(con, table_or_query: str, out: Path) -> int:
    tmp = out.with_name(f".{out.name}.tmp")
    run(
        con,
        f"COPY ({table_or_query}) TO {lit(tmp)} (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 100000)",
    )
    tmp.replace(out)
    return out.stat().st_size


def run(con, sql: str) -> list[tuple]:
    return con.execute(sql).fetchall()


def count(con, sql: str) -> int:
    return int(run(con, sql)[0][0] or 0)


def load_primary(con, raw: Path) -> int:
    run(
        con,
        f"""
        CREATE OR REPLACE TEMP TABLE angel_raw AS
        SELECT * FROM read_json({lit(raw)}, format = 'array', compression = '{compression(raw)}',
            columns = {{token: 'VARCHAR', symbol: 'VARCHAR', name: 'VARCHAR', expiry: 'VARCHAR',
                        strike: 'VARCHAR', lotsize: 'VARCHAR', instrumenttype: 'VARCHAR',
                        exch_seg: 'VARCHAR', tick_size: 'VARCHAR', freeze_qty: 'VARCHAR'}})
        WHERE exch_seg IN ('NSE', 'NFO', 'BSE', 'BFO', 'MCX')
        """,
    )
    run(
        con,
        r"""
        CREATE OR REPLACE TEMP TABLE primary_rows AS
        WITH src AS (
            SELECT
                trim(token) AS raw_token,
                trim(symbol) AS symbol,
                coalesce(nullif(trim(name), ''), nullif(regexp_extract(trim(symbol),
                    '^(.+?)[0-9]{2}(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)', 1), ''), '') AS name,
                exch_seg,
                upper(trim(coalesce(instrumenttype, ''))) AS itype,
                try_strptime(nullif(trim(expiry), ''), '%d%b%Y')::DATE AS expiry,
                try_cast(strike AS DOUBLE) AS strike_paise,
                try_cast(try_cast(lotsize AS DOUBLE) AS INTEGER) AS raw_lot,
                try_cast(tick_size AS DOUBLE) AS tick_paise,
                try_cast(try_cast(freeze_qty AS DOUBLE) AS INTEGER) AS raw_freeze
            FROM angel_raw
        ),
        typed AS (
            SELECT *,
                CASE
                    WHEN itype = 'AMXIDX' THEN CASE exch_seg
                        WHEN 'NSE' THEN 'NSE_INDEX' WHEN 'BSE' THEN 'BSE_INDEX' WHEN 'MCX' THEN 'MCX_INDEX' END
                    WHEN exch_seg = 'NSE' AND itype = '' AND symbol LIKE '%-%' THEN 'NSE_EQ'
                    WHEN exch_seg = 'BSE' AND itype = '' THEN 'BSE_EQ'
                    WHEN exch_seg = 'NFO' AND itype IN ('FUTIDX', 'FUTSTK', 'OPTIDX', 'OPTSTK') THEN 'NSE_FO'
                    WHEN exch_seg = 'BFO' AND itype IN ('FUTIDX', 'FUTSTK', 'OPTIDX', 'OPTSTK') THEN 'BSE_FO'
                    WHEN exch_seg = 'MCX' AND itype IN ('FUTCOM', 'FUTIDX', 'OPTFUT', 'OPTIDX') THEN 'MCX_FO'
                END AS segment,
                CASE
                    WHEN itype = 'AMXIDX' THEN 'INDEX'
                    WHEN itype LIKE 'FUT%' THEN 'FUT'
                    WHEN itype LIKE 'OPT%' THEN right(symbol, 2)
                    ELSE 'EQ'
                END AS instrument_type
            FROM src
        ),
        keyed AS (
            SELECT *,
                CASE
                    WHEN instrument_type = 'INDEX' AND length(raw_token) = 8 AND raw_token LIKE '999%'
                        THEN substr(raw_token, 4)
                    ELSE raw_token
                END::BIGINT AS token
            FROM typed
            WHERE segment IS NOT NULL
              AND regexp_full_match(raw_token, '[0-9]{1,12}')
              AND instrument_type IN ('EQ', 'FUT', 'CE', 'PE', 'INDEX')
              AND NOT (upper(symbol) LIKE '%NSETEST%' OR upper(name) LIKE '%NSETEST%'
                       OR upper(symbol) LIKE '%BSETEST%' OR upper(name) LIKE '%BSETEST%')
              AND NOT (segment = 'NSE_EQ' AND symbol LIKE '%-MF')
              AND NOT (instrument_type = 'INDEX' AND (upper(symbol) LIKE '%-NAV' OR upper(symbol) LIKE '%INAV%'))
              AND (instrument_type = 'INDEX' OR coalesce(raw_lot, 0) > 0)
              AND (instrument_type IN ('EQ', 'INDEX') OR expiry IS NOT NULL)
              AND (instrument_type NOT IN ('CE', 'PE') OR strike_paise > 0)
        )
        SELECT
            segment || ':' || token AS key,
            segment,
            split_part(segment, '_', 1) AS exchange,
            token,
            symbol,
            name,
            CASE instrument_type
                WHEN 'EQ' THEN CASE WHEN segment = 'NSE_EQ' AND symbol LIKE '%-EQ' THEN name ELSE symbol END
                WHEN 'INDEX' THEN symbol
                WHEN 'FUT' THEN name || ' ' || upper(strftime(expiry, '%d %b %Y')) || ' FUT'
                ELSE name || ' ' || upper(strftime(expiry, '%d %b %Y')) || ' '
                    || regexp_replace(regexp_replace((round(strike_paise) / 100)::DECIMAL(12, 2)::VARCHAR,
                                                     '0+$', ''), '\.$', '')
                    || ' ' || instrument_type
            END AS display_name,
            instrument_type,
            CASE
                WHEN segment = 'NSE_EQ' THEN regexp_extract(symbol, '-([A-Z0-9]+)$', 1)
                WHEN instrument_type IN ('FUT', 'CE', 'PE') THEN itype
            END AS series,
            CASE WHEN instrument_type IN ('EQ', 'INDEX') THEN NULL ELSE expiry END AS expiry,
            CASE WHEN instrument_type IN ('CE', 'PE')
                THEN (round(strike_paise) / 100)::DECIMAL(12, 2) END AS strike,
            (nullif(round(tick_paise), 0) / 100)::DECIMAL(12, 2) AS tick_size,
            CASE WHEN instrument_type = 'INDEX' THEN 1 ELSE raw_lot END AS lot_size,
            CASE WHEN instrument_type = 'INDEX' THEN NULL ELSE nullif(raw_freeze, 0) END AS freeze_qty,
            CASE
                WHEN instrument_type = 'INDEX' OR coalesce(raw_freeze, 0) <= 0 THEN NULL
                WHEN segment = 'NSE_FO' THEN nullif((raw_freeze - 1) // raw_lot * raw_lot, 0)
                WHEN segment IN ('BSE_FO', 'MCX_FO') THEN raw_freeze
                ELSE nullif(raw_freeze - 1, 0)
            END AS max_order_qty,
            instrument_type <> 'INDEX' AS tradable,
            raw_token,
            exch_seg,
            raw_lot,
            raw_freeze
        FROM keyed
        QUALIFY row_number() OVER (PARTITION BY segment, token ORDER BY expiry NULLS FIRST, symbol) = 1
        """,
    )
    columns = ", ".join(INSTRUMENT_COLUMNS)
    run(con, f"CREATE OR REPLACE TEMP TABLE instruments AS SELECT {columns} FROM primary_rows ORDER BY key")
    run(con, _INDEX_NAMES_SQL)
    return count(con, "SELECT count(*) FROM angel_raw")


_INDEX_NAMES_SQL = f"""
    CREATE OR REPLACE TEMP TABLE index_names AS
    SELECT DISTINCT segment, key, {norm("symbol")} AS norm, 0 AS preference FROM instruments
    WHERE instrument_type = 'INDEX'
    UNION
    SELECT DISTINCT segment, key, {norm("name")} AS norm, 1 AS preference FROM instruments
    WHERE instrument_type = 'INDEX' AND name <> ''
"""


def use_existing_instruments(con, path: Path) -> None:
    run(con, f"CREATE OR REPLACE TEMP TABLE instruments AS SELECT * FROM read_parquet({lit(path)})")
    run(con, _INDEX_NAMES_SQL)


def write_instruments(con, out: Path) -> int:
    return copy_parquet(con, "SELECT * FROM instruments ORDER BY key", out)


def stage_primary_symbols(con) -> int:
    run(
        con,
        f"""
        CREATE OR REPLACE TEMP TABLE stage AS
        SELECT segment, token::VARCHAR AS exchange_token,
               CASE WHEN instrument_type = 'INDEX' THEN {norm("symbol")} END AS index_name,
               symbol, raw_token AS broker_token, exch_seg AS broker_exchange,
               raw_lot AS lot_size, expiry, nullif(raw_freeze, 0) AS freeze_qty
        FROM primary_rows
        """,
    )
    return count(con, "SELECT count(*) FROM stage")


def stage_kite(con, raw: Path) -> int:
    run(
        con,
        f"""
        CREATE OR REPLACE TEMP TABLE stage AS
        SELECT
            CASE
                WHEN segment = 'INDICES' AND exchange IN ('NSE', 'BSE', 'MCX') THEN exchange || '_INDEX'
                WHEN segment = 'INDICES' THEN NULL
                ELSE CASE exchange WHEN 'NSE' THEN 'NSE_EQ' WHEN 'NFO' THEN 'NSE_FO' WHEN 'BSE' THEN 'BSE_EQ'
                                   WHEN 'BFO' THEN 'BSE_FO' WHEN 'MCX' THEN 'MCX_FO' END
            END AS segment,
            trim(exchange_token) AS exchange_token,
            CASE WHEN segment = 'INDICES' THEN {norm("tradingsymbol")} END AS index_name,
            tradingsymbol AS symbol,
            trim(instrument_token) AS broker_token,
            exchange AS broker_exchange,
            try_cast(try_cast(lot_size AS DOUBLE) AS INTEGER) AS lot_size,
            try_cast(nullif(expiry, '') AS DATE) AS expiry,
            NULL::INTEGER AS freeze_qty
        FROM read_csv({lit(raw)}, header = true, all_varchar = true, compression = '{compression(raw)}')
        WHERE exchange IN ('NSE', 'NFO', 'BSE', 'BFO', 'MCX')
        """,
    )
    run(con, "DELETE FROM stage WHERE segment IS NULL")
    return count(con, "SELECT count(*) FROM stage")


def stage_fyers(con, raws: dict[str, Path]) -> int:
    parts = []
    for name, raw in raws.items():
        segment, index_segment = FYERS_FILES[name]
        segment_sql = (
            f"CASE WHEN symbol LIKE '%-INDEX' THEN '{index_segment}' ELSE '{segment}' END"
            if index_segment
            else f"'{segment}'"
        )
        parts.append(
            f"""
            SELECT
                {segment_sql} AS segment,
                trim(exchange_token) AS exchange_token,
                CASE WHEN symbol LIKE '%-INDEX'
                    THEN {norm("regexp_replace(split_part(symbol, ':', 2), '-INDEX$', '')")} END AS index_name,
                trim(symbol) AS symbol,
                trim(fytoken) AS broker_token,
                split_part(symbol, ':', 1) AS broker_exchange,
                try_cast(try_cast(lot_size AS DOUBLE) AS INTEGER) AS lot_size,
                CASE WHEN try_cast(expiry AS BIGINT) > 0
                    THEN (TIMESTAMP '1970-01-01' + to_seconds(try_cast(expiry AS BIGINT) + 19800))::DATE
                END AS expiry,
                NULL::INTEGER AS freeze_qty
            FROM read_csv({lit(raw)}, header = false, all_varchar = true, null_padding = true,
                          names = {FYERS_COLUMNS!r}, compression = '{compression(raw)}')
            WHERE symbol IS NOT NULL
            """
        )
    run(con, "CREATE OR REPLACE TEMP TABLE stage AS " + " UNION ALL ".join(parts))
    return count(con, "SELECT count(*) FROM stage")


def stage_fivepaisa(con, raw: Path) -> int:
    run(
        con,
        f"""
        CREATE OR REPLACE TEMP TABLE stage AS
        SELECT
            CASE Exch || ExchType
                WHEN 'NC' THEN 'NSE_EQ' WHEN 'ND' THEN 'NSE_FO' WHEN 'BC' THEN 'BSE_EQ'
                WHEN 'BD' THEN 'BSE_FO' WHEN 'MD' THEN 'MCX_FO'
            END AS segment,
            trim(ScripCode) AS exchange_token,
            NULL AS index_name,
            trim(Name) AS symbol,
            trim(ScripCode) AS broker_token,
            Exch AS broker_exchange,
            try_cast(try_cast(LotSize AS DOUBLE) AS INTEGER) AS lot_size,
            try_cast(left(nullif(trim(Expiry), ''), 10) AS DATE) AS expiry,
            nullif(try_cast(try_cast(QtyLimit AS DOUBLE) AS INTEGER), 0) AS freeze_qty
        FROM read_csv({lit(raw)}, header = true, all_varchar = true, compression = '{compression(raw)}')
        """,
    )
    run(con, "DELETE FROM stage WHERE segment IS NULL")
    return count(con, "SELECT count(*) FROM stage")


def stage_pocketful(con, raw: Path) -> int:
    with tempfile.TemporaryDirectory(dir=raw.parent, prefix=".pocketful-") as tmp:
        files = []
        with gzip.open(raw) if raw.suffix == ".gz" else raw.open("rb") as packed:
            with zipfile.ZipFile(packed) as archive:
                members = archive.infolist()
                if len(members) > MAX_ZIP_MEMBERS:
                    raise ValueError(f"the ZIP lists {len(members)} files; at most {MAX_ZIP_MEMBERS} are read")
                for member in members:
                    name = member.filename
                    exchange = Path(name).name.removesuffix("CompactScrip.csv")
                    if exchange not in POCKETFUL_FILES or not name.endswith("CompactScrip.csv"):
                        continue
                    if name != f"{exchange}CompactScrip.csv":
                        raise ValueError("the ZIP has an exchange file inside a folder; its files must be flat")
                    if member.file_size > MAX_ZIP_MEMBER_BYTES:
                        raise ValueError(
                            f"{name} in the ZIP is {member.file_size:,} bytes; at most "
                            f"{MAX_ZIP_MEMBER_BYTES:,} are read"
                        )
                    target = Path(tmp) / f"{exchange}.csv"
                    with archive.open(member) as source, target.open("wb") as out:
                        copied = 0
                        while chunk := source.read(1 << 20):
                            copied += len(chunk)
                            if copied > MAX_ZIP_MEMBER_BYTES:
                                raise ValueError(f"{name} in the ZIP is larger than it says")
                            out.write(chunk)
                    files.append(target)
        if not files:
            raise ValueError("the ZIP has no exchange CompactScrip files")
        segments = " ".join(
            f"WHEN '{exchange}' THEN '{segment}'" for exchange, segment in POCKETFUL_FILES.items()
        )
        sources = ", ".join(lit(path) for path in files)
        run(
            con,
            f"""
            CREATE OR REPLACE TEMP TABLE stage AS
            SELECT
                CASE trim(exchange) {segments} END AS segment,
                trim(exchange_token) AS exchange_token,
                NULL AS index_name,
                trim(trading_symbol) AS symbol,
                trim(exchange_token) AS broker_token,
                trim(exchange) AS broker_exchange,
                try_cast(try_cast(lot_size AS DOUBLE) AS INTEGER) AS lot_size,
                try_strptime(nullif(trim(expiry), ''), '%d-%b-%Y')::DATE AS expiry,
                NULL::INTEGER AS freeze_qty
            FROM read_csv([{sources}], header = true, all_varchar = true, union_by_name = true)
            WHERE trim(exchange) <> 'MCX' OR upper(trim(instrument_name)) LIKE 'FUT%'
               OR upper(trim(instrument_name)) LIKE 'OPT%'
            """,
        )
    run(con, "DELETE FROM stage WHERE segment IS NULL OR exchange_token IS NULL")
    return count(con, "SELECT count(*) FROM stage")


UPSTOX_SEGMENTS = ("NSE_EQ", "NSE_FO", "BSE_EQ", "BSE_FO", "MCX_FO", "NSE_INDEX", "BSE_INDEX")


def stage_upstox(con, raw: Path) -> int:
    segments = ", ".join(f"'{segment}'" for segment in UPSTOX_SEGMENTS)
    run(
        con,
        f"""
        CREATE OR REPLACE TEMP TABLE stage AS
        SELECT
            segment,
            trim(exchange_token) AS exchange_token,
            CASE WHEN ends_with(segment, '_INDEX') THEN {norm("trading_symbol")} END AS index_name,
            trim(trading_symbol) AS symbol,
            trim(instrument_key) AS broker_token,
            segment AS broker_exchange,
            try_cast(try_cast(lot_size AS DOUBLE) AS INTEGER) AS lot_size,
            CASE WHEN try_cast(expiry AS BIGINT) > 0
                THEN (TIMESTAMP '1970-01-01' + to_seconds(try_cast(expiry AS BIGINT) // 1000 + 19800))::DATE
            END AS expiry,
            nullif(try_cast(try_cast(freeze_quantity AS DOUBLE) AS INTEGER), 0) AS freeze_qty
        FROM read_json({lit(raw)}, format = 'array', compression = '{compression(raw)}',
            columns = {{segment: 'VARCHAR', exchange_token: 'VARCHAR', trading_symbol: 'VARCHAR',
                        instrument_key: 'VARCHAR', lot_size: 'VARCHAR', expiry: 'VARCHAR',
                        freeze_quantity: 'VARCHAR'}})
        WHERE segment IN ({segments}) AND nullif(trim(instrument_key), '') IS NOT NULL
        """,
    )
    return count(con, "SELECT count(*) FROM stage")


def stage_arrow(con, raw: Path) -> int:
    segment = " ".join(f"WHEN '{seg}' THEN '{ours}'" for seg, (ours, _) in ARROW_SEGMENTS.items())
    exchange = " ".join(f"WHEN '{seg}' THEN '{code}'" for seg, (_, code) in ARROW_SEGMENTS.items())
    run(
        con,
        f"""
        CREATE OR REPLACE TEMP TABLE stage AS
        SELECT
            CASE trim(ExchSeg) {segment} END AS segment,
            trim(ExchangeID) AS exchange_token,
            CASE WHEN ends_with(trim(ExchSeg), 'IDX') THEN {norm("Symbol")} END AS index_name,
            CASE WHEN ends_with(trim(ExchSeg), 'IDX') THEN trim(Symbol) ELSE trim(TradingSymbol) END AS symbol,
            trim(Token) AS broker_token,
            CASE trim(ExchSeg) {exchange} END AS broker_exchange,
            try_cast(try_cast(LotSize AS DOUBLE) AS INTEGER) AS lot_size,
            try_strptime(nullif(trim(Expiry), ''), '%d-%b-%Y')::DATE AS expiry,
            nullif(try_cast(try_cast(FreezeQty AS DOUBLE) AS INTEGER), 0) AS freeze_qty
        FROM read_csv({lit(raw)}, header = true, all_varchar = true, compression = '{compression(raw)}')
        """,
    )
    run(
        con,
        "DELETE FROM stage WHERE segment IS NULL OR coalesce(symbol, '') = '' OR coalesce(exchange_token, '') = ''",
    )
    return count(con, "SELECT count(*) FROM stage")


def stage_nubra(con, raws: dict[str, Path]) -> int:
    files = [raws[exchange] for exchange in NUBRA_EXCHANGES if exchange in raws]
    if not files:
        raise ValueError("no NSE, BSE or MCX instrument list was downloaded")
    run(
        con,
        """
        CREATE OR REPLACE TEMP TABLE stage (
            segment VARCHAR, exchange_token VARCHAR, index_name VARCHAR, symbol VARCHAR,
            broker_token VARCHAR, broker_exchange VARCHAR, lot_size INTEGER, expiry DATE, freeze_qty INTEGER
        )
        """,
    )
    for path in files:
        run(
            con,
            f"""
            INSERT INTO stage
            WITH rows AS (
                SELECT upper(trim(coalesce(r.exchange, file_exchange))) AS exch,
                       upper(trim(r.derivative_type)) AS kind, r.*
                FROM (
                    SELECT exchange AS file_exchange, unnest(refdata) AS r
                    FROM read_json({lit(path)}, format = 'auto', maximum_object_size = {NUBRA_MAX_FILE},
                        compression = '{compression(path)}',
                        columns = {{exchange: 'VARCHAR', refdata: '{NUBRA_ROW}'}})
                )
            )
            SELECT
                CASE
                    WHEN kind = 'STOCK' AND exch IN ('NSE', 'BSE') THEN exch || '_EQ'
                    WHEN kind IN ('FUT', 'OPT') AND exch IN ('NSE', 'BSE', 'MCX') THEN exch || '_FO'
                END,
                trim(token),
                NULL,
                trim(stock_name),
                trim(ref_id),
                exch,
                try_cast(try_cast(lot_size AS DOUBLE) AS INTEGER),
                try_strptime(nullif(trim(expiry), ''), '%Y%m%d')::DATE,
                NULL
            FROM rows
            """,
        )
    run(
        con,
        "DELETE FROM stage WHERE segment IS NULL OR coalesce(exchange_token, '') = '' "
        "OR coalesce(broker_token, '') = '' OR coalesce(symbol, '') = ''",
    )
    return count(con, "SELECT count(*) FROM stage")


def stage_kotak(con, raws: dict[str, Path]) -> int:
    files = [(name, raws[name]) for name in KOTAK_FILES if name in raws]
    if not files:
        raise ValueError("no NSE, BSE or MCX scrip master file was downloaded")
    run(
        con,
        """
        CREATE OR REPLACE TEMP TABLE stage (
            segment VARCHAR, exchange_token VARCHAR, index_name VARCHAR, symbol VARCHAR,
            broker_token VARCHAR, broker_exchange VARCHAR, lot_size INTEGER, expiry DATE, freeze_qty INTEGER
        )
        """,
    )
    for name, path in files:
        derivative = name.endswith("_fo")
        offset = KOTAK_EXPIRY_OFFSET.get(name, 0)
        run(
            con,
            f"""
            INSERT INTO stage
            SELECT
                '{KOTAK_FILES[name]}',
                trim(pSymbol),
                NULL,
                trim(pTrdSymbol),
                trim(pSymbol),
                '{name}',
                {"try_cast(try_cast(lLotSize AS DOUBLE) AS INTEGER)" if derivative else "1"},
                CASE WHEN try_cast(lExpiryDate AS BIGINT) > 0
                    THEN (TIMESTAMP '1970-01-01' + to_seconds(try_cast(lExpiryDate AS BIGINT) + {offset}))::DATE
                END,
                {"nullif(try_cast(try_cast(lFreezeQty AS DOUBLE) AS INTEGER), 0)" if derivative else "NULL"}
            FROM read_csv({lit(path)}, header = true, all_varchar = true, compression = '{compression(path)}')
            WHERE lower(trim(pExchSeg)) = '{name}'
            """,
        )
    run(
        con,
        "DELETE FROM stage WHERE coalesce(exchange_token, '') = '' OR coalesce(symbol, '') = ''",
    )
    return count(con, "SELECT count(*) FROM stage")


def build_symbols(con, broker: str) -> int:
    mcx = MCX_MULTIPLIER[broker]
    run(
        con,
        """
        CREATE OR REPLACE TEMP TABLE candidates AS
        SELECT * FROM (
            SELECT s.segment || ':' || s.exchange_token AS key, s.*
            FROM stage s
            WHERE NOT ends_with(s.segment, '_INDEX')
        )
        UNION ALL BY NAME
        SELECT * FROM (
            SELECT n.key, s.*
            FROM stage s JOIN index_names n ON n.segment = s.segment AND n.norm = s.index_name
            WHERE ends_with(s.segment, '_INDEX')
            QUALIFY row_number() OVER (PARTITION BY s.broker_token ORDER BY n.preference) = 1
        )
        """,
    )
    run(
        con,
        f"""
        CREATE OR REPLACE TEMP TABLE joined AS
        SELECT c.*, i.segment AS i_segment, i.expiry AS i_expiry, i.lot_size AS i_lot,
               i.max_order_qty AS i_max,
               CASE
                   WHEN i.segment IN ('NSE_EQ', 'BSE_EQ') THEN 1
                   WHEN i.segment IN ('NSE_FO', 'BSE_FO') THEN i.lot_size
                   WHEN i.segment = 'MCX_FO' THEN {mcx}
               END::INTEGER AS qty_multiplier,
               c.expiry IS NOT NULL AND i.expiry IS NOT NULL AND c.expiry <> i.expiry AS expiry_mismatch
        FROM candidates c JOIN instruments i USING (key)
        """,
    )
    mismatches = count(
        con,
        f"""
        SELECT count(*) FROM joined
        WHERE expiry_mismatch
           OR (i_segment IN ('NSE_FO', 'BSE_FO') AND lot_size IS NOT NULL AND lot_size <> i_lot)
           OR (i_segment IN ('NSE_FO', 'BSE_FO') AND {"TRUE" if broker in FREEZE_CHECKED else "FALSE"}
               AND freeze_qty IS NOT NULL AND i_max IS NOT NULL AND freeze_qty <> i_max)
        """,
    )
    columns = ", ".join(
        "broker_token AS token"
        if c == "token"
        else "broker_exchange AS exchange"
        if c == "exchange"
        else "coalesce(expiry, i_expiry) AS expiry"
        if c == "expiry"
        else c
        for c in SYMBOL_COLUMNS
    )
    run(
        con,
        f"""
        CREATE OR REPLACE TEMP TABLE symbols AS
        SELECT {columns} FROM joined WHERE NOT expiry_mismatch
        QUALIFY row_number() OVER (PARTITION BY key ORDER BY symbol) = 1
        ORDER BY key
        """,
    )
    return mismatches


def lower_limits(con, symbol_files: Iterable[Path]) -> int:
    files = [path for path in symbol_files if path.is_file()]
    if not files:
        return 0
    run(
        con,
        f"""
        CREATE OR REPLACE TEMP TABLE lowest_limits AS
        SELECT s.key, min(s.freeze_qty // i.lot_size * i.lot_size) AS lowest
        FROM read_parquet([{", ".join(lit(path) for path in files)}], union_by_name = true) s
        JOIN instruments i USING (key)
        WHERE i.segment IN ('NSE_FO', 'BSE_FO') AND i.lot_size > 0 AND s.freeze_qty >= i.lot_size
        GROUP BY s.key
        """,
    )
    lowered = count(
        con,
        """
        SELECT count(*) FROM instruments i JOIN lowest_limits l USING (key)
        WHERE i.max_order_qty IS NULL OR l.lowest < i.max_order_qty // i.lot_size * i.lot_size
        """,
    )
    if lowered:
        run(
            con,
            """
            UPDATE instruments SET max_order_qty = l.lowest FROM lowest_limits l
            WHERE instruments.key = l.key
              AND (
                  instruments.max_order_qty IS NULL
                  OR l.lowest < instruments.max_order_qty // instruments.lot_size * instruments.lot_size
              )
            """,
        )
    return lowered


@dataclass(frozen=True)
class Override:
    segment: str
    underlying: str
    kind: str | None
    expiry: date
    onward: bool
    lot_size: int | None
    max_order_qty: int | None


KIND_TYPES = {"FUT": "('FUT')", "OPT": "('CE', 'PE')", None: "('FUT', 'CE', 'PE')"}


def _apply_override(con, override: Override) -> None:
    con.execute(
        f"""
        UPDATE published SET
            lot_size = coalesce($lot, lot_size),
            max_order_qty = CASE
                WHEN $max IS NOT NULL THEN $max
                WHEN $lot IS NOT NULL AND segment = 'NSE_FO' AND freeze_qty IS NOT NULL
                    THEN nullif((freeze_qty - 1) // $lot * $lot, 0)
                ELSE max_order_qty
            END
        WHERE segment = $segment AND upper(name) = upper($underlying)
          AND instrument_type IN {KIND_TYPES[override.kind]}
          AND (expiry = $expiry OR ($onward AND expiry >= $expiry))
        """,
        {
            "lot": override.lot_size,
            "max": override.max_order_qty,
            "segment": override.segment,
            "underlying": override.underlying,
            "expiry": override.expiry,
            "onward": override.onward,
        },
    )


def publish(con, base: Path, out: Path, overrides: Iterable[Override] = ()) -> int:
    overrides = list(overrides)
    names = [INSTRUMENTS_FILE, *sorted(p.name for p in base.glob("symbols_*.parquet"))]
    staged: list[tuple[Path, Path]] = []
    changed = 0
    try:
        if overrides:
            run(con, f"CREATE OR REPLACE TEMP TABLE published AS SELECT * FROM read_parquet({lit(base / INSTRUMENTS_FILE)})")
            for override in overrides:
                _apply_override(con, override)
            run(
                con,
                f"""
                CREATE OR REPLACE TEMP TABLE lot_changes AS
                SELECT p.key, p.segment, p.lot_size AS new_lot
                FROM published p JOIN read_parquet({lit(base / INSTRUMENTS_FILE)}) b USING (key)
                WHERE p.lot_size IS DISTINCT FROM b.lot_size
                """,
            )
            changed = count(
                con,
                f"""
                SELECT count(*) FROM published p JOIN read_parquet({lit(base / INSTRUMENTS_FILE)}) b USING (key)
                WHERE p.lot_size IS DISTINCT FROM b.lot_size OR p.max_order_qty IS DISTINCT FROM b.max_order_qty
                """,
            )
        lots_changed = bool(overrides) and count(con, "SELECT count(*) FROM lot_changes") > 0
        for name in names:
            tmp = out / f".{name}.publish"
            if name == INSTRUMENTS_FILE and overrides:
                run(con, f"COPY (SELECT * FROM published ORDER BY key) TO {lit(tmp)} (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 100000)")
            elif name != INSTRUMENTS_FILE and lots_changed:
                broker = name.removeprefix("symbols_").removesuffix(".parquet")
                in_units = "TRUE" if MCX_MULTIPLIER.get(broker) == "i.lot_size" else "FALSE"
                run(con, f"CREATE OR REPLACE TEMP TABLE published_symbols AS SELECT * FROM read_parquet({lit(base / name)})")
                run(
                    con,
                    f"""
                    UPDATE published_symbols SET qty_multiplier = c.new_lot FROM lot_changes c
                    WHERE published_symbols.key = c.key AND published_symbols.qty_multiplier IS NOT NULL
                      AND (c.segment IN ('NSE_FO', 'BSE_FO') OR (c.segment = 'MCX_FO' AND {in_units}))
                    """,
                )
                run(con, f"COPY (SELECT * FROM published_symbols ORDER BY key) TO {lit(tmp)} (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 100000)")
            else:
                shutil.copyfile(base / name, tmp)
            staged.append((tmp, out / name))
        for tmp, target in sorted(staged, key=lambda item: item[1].name == INSTRUMENTS_FILE):
            tmp.replace(target)
        staged = []
    finally:
        for tmp, _ in staged:
            tmp.unlink(missing_ok=True)
    return changed


def write_symbols(con, out: Path) -> int:
    return copy_parquet(con, "SELECT * FROM symbols", out)


def missing_segments(con, expected: Iterable[str]) -> list[str]:
    found = {row[0] for row in run(con, "SELECT DISTINCT segment FROM stage")}
    return [segment for segment in expected if segment not in found]


def carry_segments(con, previous: Path, segments: Iterable[str]) -> int:
    wanted = ", ".join(lit(segment) for segment in segments)
    before = count(con, "SELECT count(*) FROM symbols")
    run(
        con,
        f"""
        INSERT INTO symbols BY NAME
        SELECT s.* FROM read_parquet({lit(previous)}) s
        JOIN instruments i ON i.key = s.key AND i.expiry IS NOT DISTINCT FROM s.expiry
        WHERE i.segment IN ({wanted}) AND s.key NOT IN (SELECT key FROM symbols)
        """,
    )
    return count(con, "SELECT count(*) FROM symbols") - before


def carry_forward(con, previous: Path) -> None:
    run(
        con,
        f"""
        CREATE OR REPLACE TEMP TABLE symbols AS
        SELECT s.* FROM read_parquet({lit(previous)}) s
        JOIN instruments i ON i.key = s.key AND i.expiry IS NOT DISTINCT FROM s.expiry
        ORDER BY s.key
        """,
    )


@dataclass
class Changes:
    new: int
    expired: int
    renamed: int


def changes(con, table: str, previous: Path | None) -> Changes | None:
    if previous is None or not previous.is_file():
        return None
    prev = f"read_parquet({lit(previous)})"
    row = run(
        con,
        f"""
        SELECT
            (SELECT count(*) FROM {table} n ANTI JOIN {prev} p
                ON p.key = n.key AND p.expiry IS NOT DISTINCT FROM n.expiry),
            (SELECT count(*) FROM {prev} p ANTI JOIN {table} n
                ON p.key = n.key AND p.expiry IS NOT DISTINCT FROM n.expiry),
            (SELECT count(*) FROM {table} n JOIN {prev} p
                ON p.key = n.key AND p.expiry IS NOT DISTINCT FROM n.expiry
                WHERE p.symbol <> n.symbol)
        """,
    )[0]
    return Changes(new=int(row[0]), expired=int(row[1]), renamed=int(row[2]))
