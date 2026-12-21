from __future__ import annotations

USER_MODULE = "volrix_user_strategy"

BUILTINS = ("bytearray", "complex", "range", "slice", "set", "frozenset", "dict", "list", "tuple", "int", "float", "str", "bool")
POLARS_TYPES = (
    "Array",
    "Binary",
    "Boolean",
    "Categorical",
    "Date",
    "Datetime",
    "Decimal",
    "Duration",
    "Enum",
    "Field",
    "Float32",
    "Float64",
    "Int8",
    "Int16",
    "Int32",
    "Int64",
    "Int128",
    "List",
    "Null",
    "Object",
    "String",
    "Struct",
    "Time",
    "UInt8",
    "UInt16",
    "UInt32",
    "UInt64",
    "Unknown",
)
PANDAS = {
    "pandas._libs.arrays": ("__pyx_unpickle_NDArrayBacked",),
    "pandas._libs.internals": ("_unpickle_block",),
    "pandas._libs.interval": ("Interval",),
    "pandas._libs.missing": ("NA",),
    "pandas._libs.tslibs.nattype": ("__nat_unpickle",),
    "pandas._libs.tslibs.offsets": (
        "BusinessDay",
        "DateOffset",
        "Day",
        "Hour",
        "Minute",
        "Second",
        "Milli",
        "Micro",
        "Nano",
        "Week",
        "MonthEnd",
        "MonthBegin",
        "BusinessMonthEnd",
        "BusinessMonthBegin",
        "QuarterEnd",
        "QuarterBegin",
        "YearEnd",
        "YearBegin",
    ),
    "pandas._libs.tslibs.period": ("Period",),
    "pandas._libs.tslibs.timedeltas": ("_timedelta_unpickle",),
    "pandas._libs.tslibs.timestamps": ("_unpickle_timestamp",),
    "pandas.core.arrays.boolean": ("BooleanArray", "BooleanDtype"),
    "pandas.core.arrays.categorical": ("Categorical",),
    "pandas.core.arrays.datetimes": ("DatetimeArray",),
    "pandas.core.arrays.floating": ("FloatingArray", "Float32Dtype", "Float64Dtype"),
    "pandas.core.arrays.integer": (
        "IntegerArray",
        "Int8Dtype",
        "Int16Dtype",
        "Int32Dtype",
        "Int64Dtype",
        "UInt8Dtype",
        "UInt16Dtype",
        "UInt32Dtype",
        "UInt64Dtype",
    ),
    "pandas.core.arrays.period": ("PeriodArray",),
    "pandas.core.arrays.string_": ("StringArray", "StringDtype"),
    "pandas.core.arrays.timedeltas": ("TimedeltaArray",),
    "pandas.core.dtypes.dtypes": ("CategoricalDtype", "DatetimeTZDtype", "PeriodDtype", "IntervalDtype"),
    "pandas.core.frame": ("DataFrame",),
    "pandas.core.indexes.base": ("Index", "_new_Index"),
    "pandas.core.indexes.category": ("CategoricalIndex",),
    "pandas.core.indexes.datetimes": ("DatetimeIndex", "_new_DatetimeIndex"),
    "pandas.core.indexes.interval": ("IntervalIndex", "_new_IntervalIndex"),
    "pandas.core.indexes.multi": ("MultiIndex",),
    "pandas.core.indexes.period": ("PeriodIndex", "_new_PeriodIndex"),
    "pandas.core.indexes.range": ("RangeIndex",),
    "pandas.core.indexes.timedeltas": ("TimedeltaIndex",),
    "pandas.core.internals.managers": ("BlockManager", "SingleBlockManager"),
    "pandas.core.series": ("Series",),
}
OTHERS = {
    "_codecs": ("encode",),
    "datetime": ("date", "datetime", "time", "timedelta", "timezone"),
    "zoneinfo": ("ZoneInfo",),
    "pytz": ("_p", "_UTC"),
    "dateutil.relativedelta": ("relativedelta",),
    "decimal": ("Decimal",),
    "fractions": ("Fraction",),
    "collections": ("OrderedDict", "defaultdict", "deque", "Counter"),
    "numpy": ("dtype", "ndarray"),
    "numpy._core.multiarray": ("_reconstruct", "scalar"),
    "numpy._core.numeric": ("_frombuffer",),
    "numpy.core.multiarray": ("_reconstruct", "scalar"),
    "numpy.core.numeric": ("_frombuffer",),
    "numpy.ma.core": ("_mareconstruct", "MaskedArray"),
    "numpy.ma": ("MaskedArray",),
    "numpy.random._pickle": ("__generator_ctor", "__bit_generator_ctor", "__randomstate_ctor"),
    "numpy.random._pcg64": ("PCG64",),
    "numpy.random._mt19937": ("MT19937",),
    "numpy.random.bit_generator": ("SeedSequence", "__pyx_unpickle_SeedSequence"),
    "polars.dataframe.frame": ("DataFrame",),
    "polars.series.series": ("Series",),
    "polars.schema": ("Schema",),
    "polars.datatypes.classes": POLARS_TYPES,
    "strategy.sdk.delta.delta_data": ("DeltaRecord",),
    "strategy.sdk.market.expiries": ("ListedExpiry",),
}
ALLOWED = frozenset(
    (module, name)
    for group in ({"builtins": BUILTINS}, PANDAS, OTHERS)
    for module, names in group.items()
    for name in names
)


def allowed(module: object, name: object) -> bool:
    return type(module) is str and type(name) is str and (module, name) in ALLOWED


def own_global(module: object, name: object) -> bool:
    return module == USER_MODULE and type(module) is str and type(name) is str and name.isidentifier()
