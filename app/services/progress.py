"""總表進度：總額沒填＝不限量。剩餘量、進度只算有總額的列；不限量的列另外統計已出貨／預扣。"""
from sqlalchemy import case, func

from app.models import MasterRow

_limited = MasterRow.total_qty.isnot(None)


def _sum_if(col, cond):
    return func.coalesce(func.sum(case((cond, col), else_=0)), 0)


# 給 select(...) 用的欄位，順序對應 view() 的參數
COLUMNS = (
    func.count(MasterRow.id),
    func.sum(MasterRow.total_qty),
    _sum_if(MasterRow.shipped_qty, _limited),
    _sum_if(MasterRow.reserved_qty, _limited),
    func.count(MasterRow.id) - func.count(MasterRow.total_qty),
    _sum_if(MasterRow.shipped_qty, ~_limited),
    _sum_if(MasterRow.reserved_qty, ~_limited),
)


def view(rows, total, shipped, reserved, unl_rows, unl_shipped, unl_reserved) -> dict:
    """total/shipped/reserved 只含有總額的列；unl_* 是不限量的列。total 為 None 表示全部不限量。"""
    rows, unl_rows = rows or 0, unl_rows or 0
    total = total if rows - unl_rows > 0 else None
    d = {"rows": rows, "total": total, "shipped": shipped or 0, "reserved": reserved or 0,
         "unl_rows": unl_rows, "unl_shipped": unl_shipped or 0, "unl_reserved": unl_reserved or 0}
    if total is not None:
        d["remain"] = total - d["shipped"]
        d["after"] = d["remain"] - d["reserved"]
        d["pct_shipped"] = round(100 * d["shipped"] / total, 1) if total else 0
        d["pct_reserved"] = round(100 * d["reserved"] / total, 1) if total else 0
    else:
        d["remain"] = d["after"] = None
    return d
