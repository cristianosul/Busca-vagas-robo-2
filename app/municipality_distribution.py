"""Ordem geográfica equilibrada para os municípios brasileiros."""
from collections import defaultdict, deque

REGIONS = (
    ("region:norte", ("AC", "AP", "AM", "PA", "RO", "RR", "TO")),
    ("region:nordeste", ("AL", "BA", "CE", "MA", "PB", "PE", "PI", "RN", "SE")),
    ("region:centro-oeste", ("DF", "GO", "MT", "MS")),
    ("region:sudeste", ("ES", "MG", "RJ", "SP")),
    ("region:sul", ("PR", "RS", "SC")),
)
STATE_TO_REGION = {uf: region for region, states in REGIONS for uf in states}
UF_CODES = {
    "RO":"11","AC":"12","AM":"13","RR":"14","PA":"15","AP":"16","TO":"17",
    "MA":"21","PI":"22","CE":"23","RN":"24","PB":"25","PE":"26","AL":"27",
    "SE":"28","BA":"29","MG":"31","ES":"32","RJ":"33","SP":"35","PR":"41",
    "SC":"42","RS":"43","MS":"50","MT":"51","GO":"52","DF":"53",
}

def _fields(item):
    if isinstance(item, dict):
        return str(item.get("code") or "").strip(), str(item.get("name") or "").strip(), str(item.get("state") or "").strip().upper()
    return str(getattr(item, "code", "")).strip(), str(getattr(item, "name", "")).strip(), str(getattr(item, "state", "")).strip().upper()

def balance_municipalities(municipalities):
    """Intercala uma UF de cada região por rodada; preserva todos os registros."""
    grouped = defaultdict(list)
    seen = set()
    for item in municipalities:
        code, name, uf = _fields(item)
        if len(code) != 7 or not code.isdigit() or not name or uf not in STATE_TO_REGION:
            raise ValueError("Catálogo contém município com código, nome ou UF inválidos.")
        if code[:2] != UF_CODES[uf]:
            raise ValueError(f"Código IBGE não corresponde à UF {uf}: {code}.")
        if code in seen:
            raise ValueError(f"Código IBGE duplicado no catálogo: {code}.")
        seen.add(code)
        grouped[uf].append(item)
    for uf in grouped:
        grouped[uf].sort(key=lambda x: (_fields(x)[1].casefold(), _fields(x)[0]))

    # Em cada rodada, visita uma UF de cada região; a posição da UF avança
    # a cada rodada, para que nenhuma UF fique sempre no início.
    cursors = {uf: 0 for _, states in REGIONS for uf in states}
    result = []
    while len(result) < len(seen):
        for _, states in REGIONS:
            available = [uf for uf in states if cursors[uf] < len(grouped[uf])]
            if not available:
                continue
            # Escolhe a próxima UF da região, alternando a partir do cursor regional.
            key = f"region:{_}"
            offset = (len(result) // max(1, len(REGIONS))) % len(states)
            ordered = states[offset:] + states[:offset]
            chosen = next((uf for uf in ordered if cursors[uf] < len(grouped[uf])), None)
            if chosen:
                result.append(grouped[chosen][cursors[chosen]])
                cursors[chosen] += 1
    if len(result) != len(seen):
        raise RuntimeError("A distribuição geográfica perdeu municípios.")
    return tuple(result)

def batch_index_by_code(municipalities, batch_size=60):
    if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size < 1:
        raise ValueError("batch_size deve ser um inteiro positivo.")
    ordered = balance_municipalities(municipalities)
    return {_fields(item)[0]: index // batch_size for index, item in enumerate(ordered)}
