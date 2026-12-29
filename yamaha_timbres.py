# -*- coding: utf-8 -*-
"""Correspondencia comum de timbres para o Yamaha PSR-E483.

Usado por reproduzir.py, reprodutor_sff2.py e converte.py para manter a mesma
regra na previa MIDI e no arquivo STY convertido. Os Bank Select inseridos por
uma substituicao preservam os metadados internos de prefixo/secao do SFF2.

Regra desta versao:
- Preserva a combinacao completa MSB/LSB/Program Change quando ela esta
  documentada na tabela de vozes do PSR-E483.
- Quando a combinacao nao e compativel, substitui somente aquele timbre.
- Usa o destino CASM/Ctb2 para identificar bateria, baixo, acordes, pad e frases.
- Para partes Bass, Pad e bateria, prioriza uma voz apropriada para a funcao.
- Para outras partes, procura primeiro o mesmo Program Change em um banco
  documentado; so depois usa uma aproximacao por familia.

Os Program Changes usados internamente sao 0-127. A Data List Yamaha mostra
os numeros como 1-128; portanto, o valor enviado e o numero da lista menos 1.

Fontes oficiais consultadas:
- PSR-E483 Data List: https://data.yamaha.com/files/download/other_assets/0/2929600/PSR-E483_PSR-E583_data_list_6multi_B0_web.pdf
- PSR-SX600 Data List: https://data.yamaha.com/files/download/other_assets/8/1346928/psrsx600_en_dl_b0.pdf
"""

from __future__ import annotations

from collections import defaultdict
from typing import Iterable

# Pares MSB/LSB reconhecidos na tabela de vozes do PSR-E483 utilizada pelo
# conversor. A verificacao e por par de banco; nao afirma que cada PC exista
# em todas as variacoes desse banco.
E483_BANK_PAIRS = set()

for _lsb in [
    0, 3, 8, 9, 16, 18, 20, 24, 25, 32, 35, 36, 37, 38, 39, 40,
    44, 48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 58, 59, 64, 65,
    96, 97, 98, 104, 105, 106, 107, 108, 109, 112, 113, 114, 115,
    116, 117, 118, 119, 120, 121, 122, 123, 124, 125, 126, 127,
]:
    E483_BANK_PAIRS.add((0, _lsb))

for _lsb in [
    0, 2, 5, 6, 9, 12, 13, 18, 20, 21, 23, 24, 25, 27, 35, 36,
    37, 38, 39, 44, 48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 58, 59,
]:
    E483_BANK_PAIRS.add((104, _lsb))

E483_BANK_PAIRS.update({
    (8, 96), (8, 97), (126, 0), (126, 1), (126, 2), (126, 3), (127, 0)
})

# Nomes das familias GM para tornar os relatorios compreensiveis.
GM_PROGRAM_NAMES = (
    "Acoustic Grand Piano", "Bright Acoustic Piano", "Electric Grand Piano",
    "Honky-tonk Piano", "Electric Piano 1", "Electric Piano 2", "Harpsichord",
    "Clavi", "Celesta", "Glockenspiel", "Music Box", "Vibraphone",
    "Marimba", "Xylophone", "Tubular Bells", "Dulcimer", "Drawbar Organ",
    "Percussive Organ", "Rock Organ", "Church Organ", "Reed Organ", "Accordion",
    "Harmonica", "Tango Accordion", "Acoustic Guitar (nylon)",
    "Acoustic Guitar (steel)", "Electric Guitar (jazz)", "Electric Guitar (clean)",
    "Electric Guitar (muted)", "Overdriven Guitar", "Distortion Guitar", "Guitar Harmonics",
    "Acoustic Bass", "Electric Bass (finger)", "Electric Bass (pick)",
    "Fretless Bass", "Slap Bass 1", "Slap Bass 2", "Synth Bass 1", "Synth Bass 2",
    "Violin", "Viola", "Cello", "Contrabass", "Tremolo Strings", "Pizzicato Strings",
    "Orchestral Harp", "Timpani", "String Ensemble 1", "String Ensemble 2",
    "Synth Strings 1", "Synth Strings 2", "Choir Aahs", "Voice Oohs", "Synth Voice",
    "Orchestra Hit", "Trumpet", "Trombone", "Tuba", "Muted Trumpet", "French Horn",
    "Brass Section", "Synth Brass 1", "Synth Brass 2", "Soprano Sax", "Alto Sax",
    "Tenor Sax", "Baritone Sax", "Oboe", "English Horn", "Bassoon", "Clarinet",
    "Piccolo", "Flute", "Recorder", "Pan Flute", "Blown Bottle", "Shakuhachi",
    "Whistle", "Ocarina", "Lead 1 (square)", "Lead 2 (sawtooth)",
    "Lead 3 (calliope)", "Lead 4 (chiff)", "Lead 5 (charang)", "Lead 6 (voice)",
    "Lead 7 (fifths)", "Lead 8 (bass + lead)", "Pad 1 (new age)", "Pad 2 (warm)",
    "Pad 3 (polysynth)", "Pad 4 (choir)", "Pad 5 (bowed)", "Pad 6 (metallic)",
    "Pad 7 (halo)", "Pad 8 (sweep)", "FX 1 (rain)", "FX 2 (soundtrack)",
    "FX 3 (crystal)", "FX 4 (atmosphere)", "FX 5 (brightness)", "FX 6 (goblins)",
    "FX 7 (echoes)", "FX 8 (sci-fi)", "Sitar", "Banjo", "Shamisen", "Koto",
    "Kalimba", "Bag Pipe", "Fiddle", "Shanai", "Tinkle Bell", "Agogo",
    "Steel Drums", "Woodblock", "Taiko Drum", "Melodic Tom", "Synth Drum",
    "Reverse Cymbal", "Guitar Fret Noise", "Breath Noise", "Seashore", "Bird Tweet",
    "Telephone Ring", "Helicopter", "Applause", "Gunshot",
)


# Tuplas exatas da lista oficial de kits do PSR-E483:
# (MSB, LSB, Program Change MIDI 0-127): nome do kit.
E483_DRUM_PATCHES = {
    (127, 0, 0): "Standard Kit 1",
    (127, 0, 91): "Real Drum Kit",
    (127, 0, 102): "HipHop Kit",
    (127, 0, 103): "Dubstep Kit",
    (127, 0, 104): "Punchy Kit",
}

# Se o banco de origem nao existir, tenta preservar o numero do kit usando
# uma combinacao de banco/PC existente no E483. Quando houver variantes para
# o mesmo PC, a escolha padrao e a primeira combinacao desta tabela.
E483_DRUM_FALLBACK_BY_PC = {}
for (_msb, _lsb, _program), _name in E483_DRUM_PATCHES.items():
    E483_DRUM_FALLBACK_BY_PC.setdefault(_program, (_msb, _lsb, _name))



# Combinacoes exatas verificadas na Voice List do PSR-E483.
# A chave usa (MSB, LSB, Program Change MIDI 0-127), nao o numero impresso
# na tabela Yamaha (1-128).
E483_VOICE_PATCHES = {
    # Pianos e pianos eletricos
    (0, 115, 0): "Live! Concert Grand Piano",
    (0, 113, 1): "Rock Piano",
    (0, 117, 0): "Warm Piano",
    (104, 9, 0): "Ambient Piano",
    (0, 112, 0): "Stereo Grand Piano",
    (0, 112, 1): "Bright Piano",
    (0, 112, 2): "MIDI Grand Piano",
    (0, 113, 2): "CP80",
    (0, 112, 3): "Honky Tonk Piano",
    (0, 127, 0): "Ballad Comp & Piano",
    (104, 51, 0): "Soft Piano Pad",
    (104, 36, 4): "Chorus Smooth Electric Piano",
    (104, 37, 4): "Phaser Smooth Electric Piano",
    (104, 38, 4): "Tremolo Smooth Electric Piano",
    (104, 39, 4): "Pan Smooth Electric Piano",
    (0, 118, 4): "Cool! Suitcase Electric Piano",
    (0, 118, 5): "Jazz Chorus Electric Piano",
    (0, 120, 4): "Phaser Electric Piano",
    (0, 119, 4): "Cool! Tremolo Electric Piano",
    (0, 121, 4): "Cool! Electric Piano",
    (0, 117, 4): "Stage Electric Piano",
    (0, 116, 4): "Vintage Electric Piano",
    (0, 114, 4): "Cool! Galaxy Electric Piano",
    (0, 113, 5): "Hyper Tines",
    (0, 114, 5): "Venus Electric Piano",
    (0, 112, 4): "Funky Electric Piano",
    (0, 112, 5): "DX Modern Electric Piano",
    # Orgaos
    (104, 54, 16): "Progressive Organ",
    (104, 51, 16): "Jazz Lead Organ",
    (104, 55, 16): "Gospel Shout Organ",
    (104, 44, 16): "Hard Rock Organ",
    (104, 53, 16): "Clean Amp Organ",
    (104, 52, 16): "Jazz Swish Organ",
    (104, 48, 16): "Jazz Light Organ",
    (104, 56, 16): "Gospel Worship Organ",
    (104, 58, 16): "8Feet Organ",
    (104, 59, 16): "White Bar Organ",
    (0, 118, 18): "Cool! Organ",
    (0, 117, 18): "Cool! Rotor Organ",
    (0, 112, 16): "Jazz Organ 1",
    (104, 49, 16): "Jazz Organ 1 + Rotary Fast",
    (0, 113, 16): "Jazz Organ 2",
    (104, 50, 16): "Jazz Organ 2 + Rotary Fast",
    (0, 112, 18): "Rock Organ",
    (0, 120, 18): "Octave Shift Organ",
    (0, 114, 18): "Purple Organ",
    (104, 57, 16): "Itende Organ",
    (0, 112, 17): "Click Organ",
    (0, 116, 16): "Bright Organ",
    (0, 127, 18): "Theater Organ",
    (0, 121, 19): "16' + 2' Organ",
    (0, 120, 19): "16' + 4' Organ",
    (8, 96, 32): "S.Art Lite Pipe Organ",
    (0, 122, 19): "Cathedral Organ",
    (0, 113, 19): "Small Organ",
    (0, 112, 19): "Pipe Organ",
    (0, 112, 20): "Reed Organ",
    (0, 112, 21): "Musette Accordion",
    (0, 113, 21): "Tutti Accordion",
    (0, 112, 22): "Sweet! Harmonica",
    (0, 0, 23): "Tango Accordion 1",
    (0, 113, 23): "Bandoneon",
    # Guitarras
    (8, 96, 0): "S.Art Lite Nylon Guitar Harmonics",
    (8, 96, 1): "S.Art Lite Steel Guitar Harmonics",
    (8, 97, 0): "S.Art Lite Nylon Guitar Slide",
    (8, 97, 1): "S.Art Lite Steel Guitar Slide",
    (8, 96, 5): "S.Art Lite Distortion Guitar",
    (0, 116, 24): "Dynamic Nylon Guitar",
    (0, 118, 29): "Dynamic Overdriven Guitar",
    (0, 121, 30): "Dynamic Distortion Guitar",
    (0, 122, 24): "Nylon Guitar",
    (0, 112, 24): "Classical Guitar",
    (104, 25, 25): "Steel Guitar",
    (0, 112, 25): "Folk Guitar",
    (0, 112, 26): "Jazz Guitar",
    (0, 117, 27): "60s Clean Guitar",
    (0, 113, 25): "12Strings Guitar",
    (0, 116, 27): "Bright Clean Guitar",
    (0, 112, 27): "Clean Guitar",
    (0, 127, 27): "Wah Guitar",
    (0, 113, 26): "Octave Guitar",
    (0, 112, 28): "Muted Guitar",
    (0, 112, 29): "Overdriven Guitar",
    (0, 112, 30): "Distortion Guitar",
    # Baixos
    (8, 96, 17): "S.Art Lite Slap Bass",
    (0, 116, 33): "Dynamic Electric Bass",
    (0, 112, 33): "Finger Bass",
    (0, 112, 32): "Acoustic Bass",
    (0, 112, 34): "Pick Bass",
    (0, 112, 35): "Fretless Bass",
    (0, 112, 36): "Slap Bass",
    (0, 112, 38): "Synth Bass 1",
    (0, 112, 39): "Synth Bass 2",
    # Cordas e vozes usadas com frequencia em estilos
    (0, 117, 49): "Live! Strings",
    (104, 23, 48): "Studio Strings",
    (0, 112, 48): "Strings",
    (0, 112, 49): "Chamber Strings",
    (0, 115, 49): "Marcato Strings",
    (0, 113, 49): "Slow Strings",
    (0, 112, 44): "Tremolo Strings",
    (0, 112, 45): "Tremolo Strings",
    (0, 112, 40): "Violin",
    (0, 113, 40): "Sweet! Violin",
    (0, 112, 42): "Cello",
    (0, 112, 43): "Contrabass",
    (0, 112, 44): "Tremolo Strings",
    (0, 112, 45): "Pizzicato Strings",
    (0, 116, 45): "Orchestra Pizzicato Strings",
    (0, 112, 46): "Harp",
    (0, 112, 48): "Strings",
    (0, 112, 49): "Chamber Strings",
    (0, 115, 49): "Marcato Strings",
    (0, 113, 49): "Slow Strings",
    (0, 117, 49): "Live! Strings",
    (0, 112, 50): "Synth Strings",
    (0, 112, 52): "Choir Voice",
    (0, 113, 52): "Vocal Ensemble",
    (0, 112, 53): "Vox Humana",
    (0, 112, 54): "Air Choir",
    (0, 112, 55): "Orchestra Hit",
}

# Fallbacks por familia General MIDI, sempre apontando para uma combinacao
# explicitamente listada para o E483. Os numeros de PC aqui sao 0-127.
E483_GM_FALLBACKS = {
    0: (0, 115, 0), 1: (0, 112, 1), 2: (0, 112, 2), 3: (0, 112, 3),
    4: (0, 112, 4), 5: (0, 114, 5), 6: (0, 112, 6), 7: (0, 112, 7),
    16: (0, 112, 16), 17: (0, 112, 17), 18: (0, 112, 18),
    19: (0, 112, 19), 20: (0, 112, 20), 21: (0, 112, 21),
    22: (0, 112, 22), 23: (0, 0, 23),
    24: (0, 112, 24), 25: (104, 25, 25), 26: (0, 112, 26),
    27: (0, 117, 27), 28: (0, 112, 28), 29: (0, 112, 29),
    30: (0, 112, 30), 31: (0, 117, 27),
    32: (0, 112, 32), 33: (0, 112, 33), 34: (0, 112, 34),
    35: (0, 112, 35), 36: (0, 112, 36), 38: (0, 112, 38),
    39: (0, 112, 39),
    40: (0, 112, 40), 42: (0, 112, 42), 43: (0, 112, 43),
    44: (0, 112, 44), 45: (0, 112, 45), 46: (0, 112, 46),
    48: (0, 112, 48), 49: (0, 112, 49), 50: (0, 112, 50),
    52: (0, 112, 52), 53: (0, 113, 52), 54: (0, 112, 54),
    55: (0, 112, 55),
}


def _part_role(part_name: str | None) -> str:
    name = (part_name or "").strip().lower().replace(" ", "")
    if "rhythm" in name or name.startswith("rhy") or "drum" in name or "percuss" in name:
        return "drums"
    if "bass" in name:
        return "bass"
    if "pad" in name:
        return "pad"
    if "chord" in name or name.startswith("chd") or "guitar" in name:
        return "chord"
    if "phrase" in name or name.startswith("phr"):
        return "phrase"
    return "other"


def _valid_patch_for_program(program: int):
    """Escolhe uma combinacao realmente presente na tabela do PSR-E483."""
    candidates = [
        (key, name) for key, name in E483_VOICE_PATCHES.items()
        if key[2] == int(program)
    ]
    if not candidates:
        return None

    # Preferir primeiro vozes de banco de usuario GM/Voice list comum, depois
    # outros bancos explicitamente documentados para o E483.
    candidates.sort(key=lambda item: (
        0 if item[0][0] == 0 and item[0][1] == 112 else
        1 if item[0][0] == 0 else 2,
        item[0][0], item[0][1]
    ))
    return candidates[0]


def _fallback_patch(program: int, role: str):
    """Resolve um fallback E483 seguro sem usar combinacoes inexistentes."""
    if role == "bass" and not 32 <= program <= 39:
        key = (0, 112, 32)
        return key, E483_VOICE_PATCHES[key], "Parte Bass: substituida por Acoustic Bass do E483"

    if role == "pad" and not 48 <= program <= 55 and not 88 <= program <= 103:
        key = (0, 112, 49)
        return key, E483_VOICE_PATCHES[key], "Parte Pad: substituida por Chamber Strings do E483"

    # Quando existe um fallback GM explicitamente definido e a combinacao
    # consta na lista oficial do E483, prefere essa voz. Isso evita, por
    # exemplo, trocar Steel Guitar por outra variante de guitarra apenas
    # porque ambas compartilham o mesmo Program Change.
    preferred = E483_GM_FALLBACKS.get(program)
    if preferred is not None and preferred in E483_VOICE_PATCHES:
        return (
            preferred,
            E483_VOICE_PATCHES[preferred],
            "Timbre equivalente da familia selecionado pela tabela de correspondencia E483",
        )

    # Se nao houver fallback especifico, procura o mesmo Program Change em
    # algum banco realmente documentado para o E483.
    exact_program = _valid_patch_for_program(program)
    if exact_program is not None:
        return exact_program[0], exact_program[1], "Mesmo Program Change em banco documentado do E483"

    # Para Program Changes sem correspondencia direta, aproxima pela familia.
    family_defaults = {
        "piano": (0, 112, 0),
        "chromatic": (0, 112, 11),
        "organ": (0, 112, 16),
        "guitar": (0, 112, 24),
        "bass": (0, 112, 32),
        "strings": (0, 112, 49),
        "ensemble": (0, 112, 49),
        "brass": (0, 112, 49),
        "reed": (0, 112, 49),
        "pipe": (0, 112, 49),
        "synth": (0, 112, 50),
        "pad": (0, 112, 49),
        "fx": (0, 112, 49),
    }
    if 0 <= program <= 7:
        family = "piano"
    elif 8 <= program <= 15:
        family = "chromatic"
    elif 16 <= program <= 23:
        family = "organ"
    elif 24 <= program <= 31:
        family = "guitar"
    elif 32 <= program <= 39:
        family = "bass"
    elif 40 <= program <= 47:
        family = "strings"
    elif 48 <= program <= 55:
        family = "ensemble"
    elif 56 <= program <= 63:
        family = "brass"
    elif 64 <= program <= 79:
        family = "reed"
    elif 80 <= program <= 87:
        family = "pipe"
    elif 88 <= program <= 95:
        family = "synth"
    elif 96 <= program <= 103:
        family = "pad"
    else:
        family = "fx"

    key = family_defaults[family]
    if key not in E483_VOICE_PATCHES:
        # Ultimo recurso: banco GM 0/0 com o numero de programa original.
        # O E483 pode reproduzir o patch GM basico; a equivalencia exata nao e
        # afirmada quando esse trio nao consta na tabela validada.
        return (0, 0, int(program)), GM_PROGRAM_NAMES[int(program)], "Fallback GM base; equivalencia exata nao confirmada na tabela E483"
    return key, E483_VOICE_PATCHES[key], f"Aproximacao pela familia {family} usando voz disponivel no E483"


def resolve_e483_voice(
    msb: int,
    lsb: int,
    program: int,
    channel: int | None = None,
    part_name: str | None = None,
) -> dict:
    """Resolve cada timbre pela tripla MSB/LSB/PC e pelo papel da parte.

    A tripla so e preservada literalmente quando aparece na tabela de vozes
    verificada. Um timbre incompatível recebe substituicao isolada, escolhida
    primeiro pela parte (bateria/baixo/pad) e depois pela familia do Program Change.
    """
    msb = int(msb) & 0x7F
    lsb = int(lsb) & 0x7F
    program = int(program) & 0x7F
    channel = int(channel) if channel is not None else None
    role = _part_role(part_name)
    if role == "other" and channel in range(9, 17):
        # Canais de destino Style padrao Yamaha: 9/10 bateria, 11 baixo,
        # 12/13 acordes, 14 pad, 15/16 frases. Tambem atende ao SFF1,
        # que nao possui nomes de parte em Ctb2.
        role = {
            9: "drums", 10: "drums", 11: "bass", 12: "chord",
            13: "chord", 14: "pad", 15: "phrase", 16: "phrase",
        }.get(channel, "other")
    source_key = (msb, lsb, program)
    if source_key in E483_VOICE_PATCHES:
        source_name = E483_VOICE_PATCHES[source_key]
    elif (msb, lsb) == (0, 0):
        source_name = GM_PROGRAM_NAMES[program]
    else:
        source_name = f"Banco Yamaha MSB {msb}/LSB {lsb}, Program Change {program} (nome nao identificado)"

    # Em SFF2, o nome da parte vindo do Ctb2 e mais confiavel do que o
    # numero do canal de origem: um canal 9/10 pode carregar outra parte.
    # No SFF1, quando nao ha nome de parte, mantemos o fallback tradicional.
    is_drum_part = role == "drums" or (not part_name and channel in (9, 10))
    if is_drum_part:
        exact_drum_name = E483_DRUM_PATCHES.get(source_key)
        if exact_drum_name:
            target = source_key
            target_name = exact_drum_name
            method = "Tripla exata de kit listada para o PSR-E483; preservada"
        else:
            target = (127, 0, 0)
            target_name = E483_DRUM_PATCHES[target]
            method = "Kit de origem nao reconhecido; substituido por Standard Kit 1 do E483"
    elif source_key in E483_VOICE_PATCHES:
        target = source_key
        target_name = E483_VOICE_PATCHES[source_key]
        method = "Tripla MSB/LSB/Program Change exata listada para o E483; preservada"
    else:
        target, target_name, method = _fallback_patch(program, role)

    changed = target != source_key
    return {
        "source_msb": msb,
        "source_lsb": lsb,
        "program": program,
        "source_name": source_name,
        "part_name": part_name or "Parte nao identificada",
        "part_role": role,
        "target_msb": target[0],
        "target_lsb": target[1],
        "target_program": target[2],
        "target_name": target_name,
        "changed": changed,
        "family": GM_PROGRAM_NAMES[program] if 0 <= program < len(GM_PROGRAM_NAMES) else source_name,
        "method": method,
    }


def clone_midi_event(event: dict) -> dict:
    clone = dict(event)
    if "data" in clone:
        clone["data"] = bytearray(clone["data"])
    if "payload" in clone:
        clone["payload"] = bytes(clone["payload"])
    return clone


def map_style_events_for_e483(events: Iterable[dict], channels=range(9, 17), part_names_by_channel: dict[int, str] | None = None) -> tuple[list[dict], list[dict]]:
    """Mapeia somente Program Changes incompatíveis com o PSR-E483.

    Os eventos de origem são clonados. Quando um timbre precisa de ajuste,
    injeta CC0/CC32 imediatamente antes do Program Change e, se necessário,
    altera o próprio Program Change original para o programa de destino.
    Os demais canais, eventos e timbres permanecem inalterados.
    """
    allowed_channels = set(int(ch) for ch in channels)  # canais MIDI 1-16
    bank_msb = defaultdict(int)
    bank_lsb = defaultdict(int)
    output = []
    remapped = []

    for event in events:
        outgoing_event = clone_midi_event(event)

        if event.get("kind") == "channel":
            status = int(event["status"])
            message_type = status & 0xF0
            source_channel = status & 0x0F
            channel_number = source_channel + 1

            if channel_number in allowed_channels and message_type == 0xB0:
                controller, value = event["data"]
                if controller == 0:
                    bank_msb[channel_number] = int(value)
                elif controller == 32:
                    bank_lsb[channel_number] = int(value)

            elif channel_number in allowed_channels and message_type == 0xC0:
                source_msb = bank_msb[channel_number]
                source_lsb = bank_lsb[channel_number]
                source_program = int(event["data"][0])
                part_name = (part_names_by_channel or {}).get(channel_number)
                resolution = resolve_e483_voice(
                    source_msb, source_lsb, source_program, channel_number, part_name
                )

                if resolution["changed"]:
                    tick = int(event["tick"])
                    # Bank Select precisa chegar antes do Program Change.
                    # Os eventos inseridos precisam herdar metadados internos
                    # (por exemplo, _sff2_scope='prefix' ou 'section'). Sem isso,
                    # o planejador SFF2 os descartaria ao separar as duas partes
                    # do plano, deixando o Program Change novo sem seu banco.
                    bank_msb_event = {
                        "tick": tick,
                        "kind": "channel",
                        "status": 0xB0 | source_channel,
                        "data": bytearray([0, resolution["target_msb"]]),
                    }
                    bank_lsb_event = {
                        "tick": tick,
                        "kind": "channel",
                        "status": 0xB0 | source_channel,
                        "data": bytearray([32, resolution["target_lsb"]]),
                    }
                    for injected in (bank_msb_event, bank_lsb_event):
                        for internal_key in ("_sff2_scope", "_source_section"):
                            if internal_key in outgoing_event:
                                injected[internal_key] = outgoing_event[internal_key]
                    output.append(bank_msb_event)
                    output.append(bank_lsb_event)
                    # Modifica o PC do próprio evento original. Não inserir
                    # outro PC antes dele, pois o PC original o sobrescreveria.
                    outgoing_event["data"][0] = resolution["target_program"]
                    item = dict(resolution)
                    item["channel"] = channel_number
                    item["part_name"] = part_name or "Parte nao identificada"
                    remapped.append(item)

        output.append(outgoing_event)

    return output, remapped


def apply_cc7_reduction(
    events: Iterable[dict],
    reduction_percent: int,
    channels=range(9, 17),
) -> list[dict]:
    """Clona eventos e aplica reducao CC7 nos canais Style informados.

    Por padrao preserva o comportamento SFF1 (canais MIDI 9-16). Em SFF2,
    o chamador pode informar os canais de origem listados no Ctb2, que podem
    estar em qualquer posicao MIDI de 1 a 16.
    """
    reduction_percent = int(reduction_percent)
    allowed_channels = {int(ch) for ch in channels}
    if not 0 <= reduction_percent <= 100:
        raise ValueError("A reducao de volume deve ficar entre 0% e 100%.")
    factor = (100 - reduction_percent) / 100.0
    result = []
    for event in events:
        item = clone_midi_event(event)
        if item.get("kind") == "channel" and (item["status"] & 0xF0) == 0xB0:
            channel = (item["status"] & 0x0F) + 1
            if channel in allowed_channels and item["data"][0] == 7:
                old_value = item["data"][1]
                item["data"][1] = max(0, min(127, int(old_value * factor + 0.5)))
        result.append(item)
    return result


# ---------------------------------------------------------------------------
# AJUSTES MANUAIS DE TIMBRE E VOLUME POR PARTE
# ---------------------------------------------------------------------------

STYLE_PART_NAMES = {
    9: "Drum1",
    10: "Drum2",
    11: "Bass",
    12: "Chord1",
    13: "Chord2",
    14: "Pad",
    15: "Phrase1",
    16: "Phrase2",
}


def _normalize_adjustment_channel_map(values):
    result = {}
    for key, value in (values or {}).items():
        try:
            result[int(key)] = value
        except (TypeError, ValueError):
            continue
    return result


def get_e483_voice_options(part_name: str | None = None, channel: int | None = None) -> list[dict]:
    """Retorna as vozes selecionaveis no PSR-E483 para uma parte.

    Para bateria, mostra somente kits listados para o instrumento. Para partes
    melodicas, inclui as vozes documentadas e os 128 programas GM basicos como
    alternativas genericas. Cada item contem MSB, LSB, PC e nome.
    """
    role = _part_role(part_name)
    if role == "other" and channel is not None:
        role = _part_role(STYLE_PART_NAMES.get(int(channel), ""))
    options = []
    if role == "drums":
        for (msb, lsb, program), name in E483_DRUM_PATCHES.items():
            options.append({"msb": msb, "lsb": lsb, "program": program, "name": name})
    else:
        for (msb, lsb, program), name in E483_VOICE_PATCHES.items():
            options.append({"msb": msb, "lsb": lsb, "program": program, "name": name})
        for program, name in enumerate(GM_PROGRAM_NAMES):
            key = (0, 0, program)
            if key not in E483_VOICE_PATCHES:
                options.append({"msb": 0, "lsb": 0, "program": program, "name": name})
    options.sort(key=lambda item: (item["name"].casefold(), item["msb"], item["lsb"], item["program"]))
    return options


def _first_section_event_index(events: Iterable[dict]) -> int:
    for index, event in enumerate(events):
        if event.get("kind") == "meta" and event.get("meta_type") == 0x06:
            text = bytes(event.get("payload", b"")).decode("latin-1", errors="ignore").strip("\x00 \t\r\n")
            compact = "".join(ch.lower() for ch in text if ch.isalnum())
            if compact.startswith(("intro", "main", "fill", "ending", "break", "sintro", "smain", "sfill", "sending")):
                return index
    return len(list(events)) if not hasattr(events, "__len__") else len(events)


def extract_style_track_inventory(
    events: Iterable[dict],
    style_format: str = "SFF1",
    part_names_by_channel: dict[int, str] | None = None,
) -> list[dict]:
    """Extrai timbre e CC7 inicial de cada canal de parte usado no estilo.

    Os canais sao apresentados em numeracao MIDI de 1 a 16. Em SFF1, usa o
    arranjo Yamaha convencional 9-16. Em SFF2, usa os canais de origem e os
    nomes de parte extraidos das tabelas Ctb2.
    """
    events = list(events)
    part_map = {int(ch): str(name) for ch, name in (part_names_by_channel or {}).items()}
    state = defaultdict(lambda: {"msb": 0, "lsb": 0, "program": None, "volume": 100})
    first_program = {}
    first_volume = {}
    used_channels = set(part_map)
    if str(style_format).upper() != "SFF2":
        used_channels.update(STYLE_PART_NAMES)
    elif not used_channels:
        for event in events:
            if event.get("kind") == "channel":
                channel_number = (int(event["status"]) & 0x0F) + 1
                if (int(event["status"]) & 0xF0) in (0x80, 0x90, 0xB0, 0xC0):
                    used_channels.add(channel_number)

    first_section_index = _first_section_event_index(events)
    scan_limit = max(first_section_index, 1)
    for index, event in enumerate(events):
        if event.get("kind") != "channel":
            continue
        status = int(event["status"])
        channel = (status & 0x0F) + 1
        message_type = status & 0xF0
        if channel in part_map or (str(style_format).upper() != "SFF2" and channel in STYLE_PART_NAMES):
            used_channels.add(channel)
        if channel not in used_channels and channel not in range(1, 17):
            continue
        if message_type == 0xB0 and len(event.get("data", ())) >= 2:
            controller, value = map(int, event["data"][:2])
            if controller == 0:
                state[channel]["msb"] = value
            elif controller == 32:
                state[channel]["lsb"] = value
            elif controller == 7:
                state[channel]["volume"] = value
                if channel not in first_volume:
                    first_volume[channel] = value
        elif message_type == 0xC0 and event.get("data"):
            state[channel]["program"] = int(event["data"][0])
            if channel not in first_program:
                first_program[channel] = (
                    state[channel]["msb"], state[channel]["lsb"], state[channel]["program"]
                )
        # Ainda nao percorreu o inicio do estilo: os ultimos valores CC antes
        # do primeiro marcador representam a configuracao inicial da parte.
        if index + 1 == scan_limit:
            pass

    inventory = []
    for channel in sorted(used_channels):
        part_name = part_map.get(channel) or STYLE_PART_NAMES.get(channel) or f"Canal {channel}"
        snapshot = first_program.get(channel)
        if snapshot is None:
            snapshot = (
                int(state[channel]["msb"]),
                int(state[channel]["lsb"]),
                int(state[channel]["program"] if state[channel]["program"] is not None else 0),
            )
        msb, lsb, program = snapshot
        resolution = resolve_e483_voice(msb, lsb, program, channel, part_name)
        base_volume = int(first_volume.get(channel, state[channel]["volume"]))
        options = get_e483_voice_options(part_name, channel)
        inventory.append({
            "channel": channel,
            "part_name": part_name,
            "part_role": resolution["part_role"],
            "source_msb": msb,
            "source_lsb": lsb,
            "source_program": program,
            "source_name": resolution["source_name"],
            "default_msb": resolution["target_msb"],
            "default_lsb": resolution["target_lsb"],
            "default_program": resolution["target_program"],
            "default_name": resolution["target_name"],
            "default_changed": resolution["changed"],
            "base_cc7": base_volume,
            "has_cc7": channel in first_volume,
            "options": options,
        })
    return inventory


def apply_voice_overrides(events: Iterable[dict], voice_overrides: dict | None) -> list[dict]:
    """Aplica timbres manuais por canal, injetando Bank Select antes do PC."""
    overrides = _normalize_adjustment_channel_map(voice_overrides)
    if not overrides:
        return [clone_midi_event(event) for event in events]

    output = []
    programmed_channels = set()
    bank_msb = defaultdict(int)
    bank_lsb = defaultdict(int)
    for event in events:
        item = clone_midi_event(event)
        if item.get("kind") == "channel":
            status = int(item["status"])
            channel = (status & 0x0F) + 1
            message_type = status & 0xF0
            if message_type == 0xB0 and len(item.get("data", ())) >= 2:
                controller, value = map(int, item["data"][:2])
                if controller == 0:
                    bank_msb[channel] = value
                elif controller == 32:
                    bank_lsb[channel] = value
            elif message_type == 0xC0 and channel in overrides and item.get("data"):
                choice = overrides[channel]
                msb = int(choice.get("msb", choice.get("target_msb", 0)))
                lsb = int(choice.get("lsb", choice.get("target_lsb", 0)))
                program = int(choice.get("program", choice.get("target_program", 0)))
                for controller, value in ((0, msb), (32, lsb)):
                    injected = {
                        "tick": int(item.get("tick", 0)),
                        "kind": "channel",
                        "status": 0xB0 | (channel - 1),
                        "data": bytearray([controller, value]),
                    }
                    for internal_key in ("_sff2_scope", "_source_section"):
                        if internal_key in item:
                            injected[internal_key] = item[internal_key]
                    output.append(injected)
                item["data"][0] = program
                bank_msb[channel], bank_lsb[channel] = msb, lsb
                programmed_channels.add(channel)
        output.append(item)

    # Se o canal nao tinha Program Change, define o patch manual no prefixo.
    for channel, choice in overrides.items():
        if channel in programmed_channels:
            continue
        msb = int(choice.get("msb", choice.get("target_msb", 0)))
        lsb = int(choice.get("lsb", choice.get("target_lsb", 0)))
        program = int(choice.get("program", choice.get("target_program", 0)))
        for controller, value in ((0, msb), (32, lsb)):
            output.insert(0, {
                "tick": 0, "kind": "channel", "status": 0xB0 | (channel - 1),
                "data": bytearray([controller, value]), "_sff2_scope": "prefix",
            })
        output.insert(0, {
            "tick": 0, "kind": "channel", "status": 0xC0 | (channel - 1),
            "data": bytearray([program]), "_sff2_scope": "prefix",
        })
    return output


def apply_channel_volume_adjustments(
    events: Iterable[dict], channel_volumes: dict | None
) -> list[dict]:
    """Aplica volume manual por canal mantendo a dinamica CC7 original.

    Cada entrada pode ser um inteiro (novo CC7) ou um dicionario com
    base_cc7 e target_cc7. Os eventos existentes sao escalados pela razao
    target/base; se nao houver CC7 no canal, um CC7 inicial e inserido.
    """
    settings = _normalize_adjustment_channel_map(channel_volumes)
    if not settings:
        return [clone_midi_event(event) for event in events]

    ratios = {}
    targets = {}
    for channel, setting in settings.items():
        if isinstance(setting, dict):
            base = int(setting.get("base_cc7", setting.get("base", 100)))
            target = int(setting.get("target_cc7", setting.get("target", base)))
        else:
            base = 100
            target = int(setting)
        target = max(0, min(127, target))
        base = max(0, min(127, base))
        ratios[channel] = target / (base if base > 0 else 100.0)
        targets[channel] = target

    result = []
    seen_cc7 = set()
    for event in events:
        item = clone_midi_event(event)
        if item.get("kind") == "channel" and (int(item["status"]) & 0xF0) == 0xB0:
            channel = (int(item["status"]) & 0x0F) + 1
            if channel in ratios and len(item.get("data", ())) >= 2 and int(item["data"][0]) == 7:
                old = int(item["data"][1])
                item["data"][1] = max(0, min(127, int(old * ratios[channel] + 0.5)))
                seen_cc7.add(channel)
        result.append(item)

    missing = set(targets) - seen_cc7
    for channel in sorted(missing):
        if targets[channel] == 100:
            continue
        result.insert(0, {
            "tick": 0, "kind": "channel", "status": 0xB0 | (channel - 1),
            "data": bytearray([7, targets[channel]]), "_sff2_scope": "prefix",
        })
    return result
