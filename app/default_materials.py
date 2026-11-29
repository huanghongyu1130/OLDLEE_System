"""預設包材（來源：客戶提供的「包材明細.xlsx」）。資料庫還沒有任何包材時，啟動會自動建立；之後可以再新增其他品項。"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Material

# (Excel 欄位, 系統分類, 名稱前綴, 單位, 品項)
_COLUMNS = [
    ("袋子", "小袋", "小袋", "個", ["20X25", "20X30", "7.6X12.7", "15X15"]),
    ("盒子", "小盒", "小盒", "個", ["#45", "#27", "#55", "#55-2", "K3"]),
    ("紙箱", "外箱", "外箱", "個", [
        "GIC270X250X100", "390X190X100", "270X250X100", "275X255X200", "263X263X107", "TH270X250X100",
        "270X250X125", "大木箱120X80X36", "大木箱86X86X42", "內圍板79X79X41", "205X205X120(3層)", "270X270X160",
        "270X270X200(5層)", "270X270X200(3層)", "270X270X250",
        "240X240X197(#10無字)英文代號HL", "240X240X197(#10有字)英文代號MD", "240X240X197(#12有字)英文代號CH",
        "240X240X197(#12無字)英文代號SD", "240X240X197(#14紅色字印刷)英文代號FG",
        "240X240X197(#14藍色字印刷)英文代號SD"]),
    ("木架", "棧板", "棧板", "塊", [
        "美式114X82", "歐式114X82", "歐式120X80", "歐式85X32", "歐式80X60", "美式120X80", "美式110X110", "美式91X91",
        "環保120X80(EPAL)", "美式挖孔122X114", "美式114X86", "密大木箱120X80", "密大木箱88X88", "美式114X89",
        "美式105X102"]),
    ("支柱", "附屬耗材", "", "支", ["支柱82", "支柱83", "支柱66", "支柱67", "支柱102", "支柱103", "支柱85", "支柱86",
                                "支柱61"]),
    ("L住", "附屬耗材", "L柱", "支", ["L42", "L82", "L66", "L102", "L85", "L61"]),
]

DEFAULT_MATERIALS = [
    {"name": f"{prefix} {v}".strip(), "category": cat, "unit": unit, "spec": f"包材明細「{col}」欄"}
    for col, cat, prefix, unit, values in _COLUMNS for v in values
]


def ensure_default_materials(db: Session) -> int:
    """包材表是空的才建立預設清單，回傳建立幾筆。"""
    if db.scalar(select(Material.id).limit(1)):
        return 0
    db.add_all(Material(**m) for m in DEFAULT_MATERIALS)
    db.commit()
    return len(DEFAULT_MATERIALS)
