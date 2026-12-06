"""Divide una boleta leída por el OCR entre varias personas (HU-25 y HU-18).

Reglas:
- Cada unidad se asigna a una o más personas. "2 x Lomo" son 2 unidades: pueden ir a personas distintas.
  Una unidad compartida (papas fritas para todos) se reparte en partes iguales entre quienes la comparten.
- El descuento se reparte proporcional a lo que consumió cada uno.
- La propina se reparte "proporcional" al consumo (por defecto, HU-25) o en partes "iguales".
  Es opcional: incluir_propina=False la deja fuera.
- Redondeo sin perder pesos: la suma de lo que paga cada uno es EXACTAMENTE el total (método del mayor resto).
"""
from fractions import Fraction


def unidades(boleta: dict) -> list[dict]:
    """Expande los ítems en unidades asignables. id = "<n° ítem>.<n° unidad>", desde 1."""
    out = []
    for i, it in enumerate(boleta["items"], 1):
        cant = max(1, it["cantidad"])
        # Si cantidad x precio no cuadra con la línea (raro), se reparte la línea en partes iguales.
        precios = [Fraction(it["total_linea"], cant)] * cant
        for u in range(cant):
            out.append({"id": f"{i}.{u + 1}", "descripcion": it["descripcion"], "precio": precios[u]})
    return out


def repartir_exacto(total: int, pesos_por_persona: dict) -> dict:
    """Reparte `total` en enteros proporcionales a los pesos, sumando exactamente `total`."""
    suma = sum(pesos_por_persona.values())
    if suma == 0:
        base = {p: Fraction(total, len(pesos_por_persona)) for p in pesos_por_persona}
    else:
        base = {p: Fraction(total) * w / suma for p, w in pesos_por_persona.items()}
    enteros = {p: int(v) for p, v in base.items()}  # piso (todos los valores son >= 0)
    faltan = total - sum(enteros.values())
    for p in sorted(base, key=lambda p: base[p] - enteros[p], reverse=True)[:faltan]:
        enteros[p] += 1
    return enteros


def dividir(boleta: dict, asignacion: dict, propina: str = "proporcional", incluir_propina: bool = True) -> dict:
    """asignacion: {id_unidad: [personas]}, por ejemplo {"1.1": ["Ana"], "4.1": ["Ana", "Benja"]}."""
    if propina not in ("proporcional", "iguales"):
        raise ValueError("propina debe ser 'proporcional' o 'iguales'")
    us = unidades(boleta)
    ids = {u["id"] for u in us}
    sin_asignar = [f"{u['id']} {u['descripcion']}" for u in us if not asignacion.get(u["id"])]
    desconocidas = sorted(set(asignacion) - ids)
    if sin_asignar or desconocidas:
        raise ValueError("Asignación incompleta. "
                         + (f"Sin asignar: {', '.join(sin_asignar)}. " if sin_asignar else "")
                         + (f"Unidades que no existen: {', '.join(desconocidas)}." if desconocidas else ""))

    personas = sorted({p for ps in asignacion.values() for p in ps})
    consumo = {p: Fraction(0) for p in personas}
    detalle = {p: [] for p in personas}
    for u in us:
        quienes = asignacion[u["id"]]
        parte = u["precio"] / len(quienes)
        for p in quienes:
            consumo[p] += parte
            detalle[p].append(u["descripcion"] + (f" (1/{len(quienes)})" if len(quienes) > 1 else ""))

    suma_items = sum(it["total_linea"] for it in boleta["items"])
    descuento = boleta.get("descuento", 0)
    monto_propina = boleta.get("propina", 0) if incluir_propina else 0

    consumo_int = repartir_exacto(suma_items, consumo)
    descuento_int = repartir_exacto(descuento, consumo)
    propina_int = repartir_exacto(monto_propina, consumo if propina == "proporcional" else {p: 1 for p in personas})

    partes = []
    for p in personas:
        partes.append({
            "persona": p,
            "consumo": consumo_int[p],
            "descuento": descuento_int[p],
            "propina": propina_int[p],
            "total": consumo_int[p] - descuento_int[p] + propina_int[p],
            "detalle": detalle[p],
        })
    total = suma_items - descuento + monto_propina
    assert sum(x["total"] for x in partes) == total, "el reparto no suma el total"
    return {"total": total, "propina_incluida": monto_propina, "modo_propina": propina, "partes": partes}
