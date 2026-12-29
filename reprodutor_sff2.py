# -*- coding: utf-8 -*-
"""
REPRODUTOR DE RITMOS YAMAHA SFF2 / SFF GE - VERSAO EXPERIMENTAL 1.3

Novidade: integra a tela Ajusta Timbres e aplica substituicoes de voz e volumes individuais na previa.

Integrado ao init.py e baseado na interface acessivel do reproduzir.py.

O que esta versao faz:
- Identifica arquivos Yamaha SFF2/SFF GE.
- Le MIDI tipo 0 com uma faixa e marcadores de secoes Yamaha.
- Interpreta os blocos CASM/CSEG/Sdec e os mapeamentos de canal em Ctb2.
- Encaminha os canais MIDI de origem para os canais de acompanhamento indicados
  pelo Ctb2 de cada secao.
- Usa o mesmo perfil Windows GM ou Yamaha PSR-E483 do reprodutor SFF1.
- Reutiliza a tabela compartilhada yamaha_timbres.py para ajustar somente
  atribuicoes de timbre incompatíveis com o PSR-E483.
- Mantem loop nas variacoes Main e reproducao unica nas demais secoes.
- Permite ajustar BPM e reducao CC7 na previa.

LIMITACOES IMPORTANTES:
- Esta e uma previa MIDI do padrao gravado. Ela nao executa integralmente NTR,
  NTT e RTR em resposta a acordes tocados ao vivo, nem simula o motor interno
  de acompanhamento do teclado.
- Partes de audio/sample incorporadas (quando presentes) nao sao reproduzidas;
  o conteudo MIDI continua disponivel para previa e o aviso e mostrado na HOME.
- A leitura de Ctb2 interpreta as tres zonas de notas e os campos NTR/NTT/RTR.
- SysEx completas do prefixo de configuracao sao enviadas ao PSR-E483 pelo WinMM.
- Eventos Bank Select inseridos pela tabela de timbres mantem o escopo prefixo/secao
  e chegam ao dispositivo antes do Program Change correspondente.
- A previa continua sem aplicar em tempo real a transposicao de acordes NTR/NTT/RTR.
- Nao converte nem grava arquivos. A conversao SFF2 sera uma etapa separada.
- Perfil suportado nesta versao: MIDI tipo 0, uma faixa, PPQN e marcadores
  de secao Yamaha conhecidos.

Requisitos: Windows 10/11, Python 3.10+, wxPython.
Execucao: py init.py
"""

from __future__ import annotations

import struct
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Optional

import wx

import reproduzir
from yamaha_timbres import (
    map_style_events_for_e483, apply_cc7_reduction, clone_midi_event,
    apply_voice_overrides, apply_channel_volume_adjustments,
)


AUDIO_CHUNKS = {"AASM", "AFIL", "AWAV", "AUDI", "FNRC", "ASEG"}


def _read_midi_container(path: Path):
    raw = Path(path).read_bytes()
    if len(raw) < 14 or raw[:4] != b"MThd":
        raise ValueError("Cabecalho MIDI MThd nao encontrado. O arquivo nao parece ser um STY reconhecivel.")

    header_length = reproduzir.read_u32(raw, 4)
    header_end = 8 + header_length
    if header_length < 6 or header_end > len(raw):
        raise ValueError("Cabecalho MIDI invalido ou incompleto.")

    midi_format, track_count, division = struct.unpack(">HHH", raw[8:14])
    chunks = reproduzir.decode_chunks(raw[header_end:])
    tracks = [body for tag, body in chunks if tag == "MTrk"]
    if midi_format != 0:
        raise ValueError(f"Formato MIDI {midi_format} nao suportado. Esperado formato 0.")
    if track_count != 1 or len(tracks) != 1:
        raise ValueError(
            f"Este reprodutor experimental exige uma faixa MIDI. Cabecalho: {track_count}; encontradas: {len(tracks)}."
        )
    if division == 0 or (division & 0x8000):
        raise ValueError("Resolucao MIDI invalida. Esperado PPQN, nao SMPTE.")

    events = reproduzir.parse_track(tracks[0])
    records, versions = reproduzir.find_section_records(events)
    return raw, midi_format, track_count, division, chunks, events, records, versions


def detect_style_format(path: Path) -> str:
    """Retorna SFF1 ou SFF2, identificados pelo marcador da faixa MIDI."""
    _raw, _fmt, _tracks, _division, _chunks, _events, _records, versions = _read_midi_container(Path(path))
    if "SFF2" in versions:
        return "SFF2"
    if "SFF1" in versions:
        return "SFF1"
    raise ValueError("Marcador SFF1/SFF2 nao encontrado. Nao foi possivel identificar o formato Yamaha.")


def _destination_part_name(destination_channel_number: int) -> str:
    """Nome padrao da parte Style indicado pelo canal de destino do CASM."""
    return {
        9: "Rhythm1",
        10: "Rhythm2",
        11: "Bass",
        12: "Chord1",
        13: "Chord2",
        14: "Pad",
        15: "Phrase1",
        16: "Phrase2",
    }.get(int(destination_channel_number), "Parte desconhecida")


def _parse_casm_sff2(payload: bytes) -> dict:
    """Le CSEG, Ctab e Ctb2, incluindo as tres zonas de notas do Ctb2.

    No Ctb2 de 47 bytes, os offsets 20 e 21 sao os limites que separam
    notas graves, medias e agudas. NTR/NTT/RTR ficam nas subestruturas
    22..27, 28..33 e 34..39, respectivamente.
    """
    outer_chunks = reproduzir.decode_chunks(payload)
    sections: set[str] = set()
    cseg_count = 0
    ctab_count = 0
    ctb2_count = 0
    section_channel_maps: dict[str, dict[int, int]] = {}
    section_part_names: dict[str, dict[int, str]] = {}
    section_source_part_names: dict[str, dict[int, str]] = {}
    channel_records: list[dict] = []
    warnings: list[str] = []
    guitar_rules: list[dict] = []

    ntr_names = {0: "Root Transposition", 1: "Root Fixed", 2: "Guitar"}
    ntt_names = {
        0: "Bypass", 1: "Melody", 2: "Chord", 3: "Melodic Minor",
        4: "Melodic Minor 5th Variation", 5: "Harmonic Minor",
        6: "Harmonic Minor 5th Variation", 7: "Natural Minor",
        8: "Natural Minor 5th Variation", 9: "Dorian", 10: "Dorian 5th Variation",
    }
    rtr_names = {
        0: "Stop", 1: "Pitch Shift", 2: "Pitch Shift to Root",
        3: "Retrigger", 4: "Retrigger to Root", 5: "Note Generator",
    }

    for outer_tag, outer_body in outer_chunks:
        if outer_tag != "CSEG":
            continue

        cseg_count += 1
        child_chunks = reproduzir.decode_chunks(outer_body)
        sdec_text = None
        for child_tag, child_body in child_chunks:
            if child_tag == "Sdec":
                sdec_text = child_body.decode("latin-1", errors="replace").strip("\x00 \t\r\n")
                break

        if sdec_text is None:
            warnings.append(f"CSEG {cseg_count}: identificador Sdec ausente; mapeamento ignorado.")
            continue

        section_names = []
        for item in sdec_text.replace(";", ",").split(","):
            section = reproduzir.canonical_section(item)
            if section and section not in section_names:
                section_names.append(section)
                sections.add(section)

        if not section_names:
            warnings.append(f"CSEG {cseg_count}: nenhum nome de secao reconhecido em Sdec.")
            continue

        for child_tag, child_body in child_chunks:
            if child_tag not in ("Ctb2", "Ctab"):
                continue

            if child_tag == "Ctb2":
                ctb2_count += 1
                if len(child_body) < 40:
                    warnings.append(
                        f"Ctb2 em {', '.join(section_names)} tem {len(child_body)} bytes; "
                        "faltam campos das subestruturas de transposicao."
                    )
            else:
                ctab_count += 1

            # Campos comuns de Ctab/Ctb2: origem, nome, destino e editavel.
            if len(child_body) < 10:
                warnings.append(
                    f"{child_tag} em {', '.join(section_names)} possui apenas {len(child_body)} bytes; mapeamento ignorado."
                )
                continue

            source_channel = int(child_body[0])
            part_name = child_body[1:9].decode("latin-1", errors="replace").strip()
            destination_channel = int(child_body[9])
            if not 0 <= source_channel <= 15 or not 8 <= destination_channel <= 15:
                warnings.append(
                    f"{child_tag} em {', '.join(section_names)} possui canal de origem/destino invalido."
                )
                continue

            destination_number = destination_channel + 1
            default_part_name = _destination_part_name(destination_number)
            display_part_name = part_name or "Parte sem nome"
            # O canal de destino e a definicao efetiva da parte de acompanhamento.
            # Nomes genericos como 'Track 15' nao substituem essa informacao.
            effective_part_name = default_part_name if (
                not part_name or part_name.lower().startswith("track ")
                or part_name.lower().startswith("track_")
            ) else part_name

            record = {
                "tag": child_tag,
                "sections": list(section_names),
                "source_channel": source_channel,
                "source_channel_number": source_channel + 1,
                "part_name": display_part_name,
                "destination_channel": destination_channel,
                "destination_channel_number": destination_number,
                "destination_part_name": default_part_name,
                "effective_part_name": effective_part_name,
                "editable": bool(child_body[10] == 0) if len(child_body) > 10 else None,
                "zones": [],
            }

            if child_tag == "Ctb2" and len(child_body) >= 40:
                record["middle_low_note"] = int(child_body[20])
                record["middle_high_note"] = int(child_body[21])
                zone_offsets = (("low", 22), ("middle", 28), ("high", 34))
                zone_active = {
                    "low": record["middle_low_note"] > 0,
                    "middle": True,
                    "high": record["middle_high_note"] < 127,
                }
                for zone_name, base in zone_offsets:
                    raw_zone = child_body[base:base + 6]
                    ntr = int(raw_zone[0])
                    ntt_raw = int(raw_zone[1])
                    ntt = ntt_raw & 0x7F
                    bass_on = bool(ntt_raw & 0x80)
                    zone = {
                        "range": zone_name,
                        "active": zone_active[zone_name],
                        "ntr": ntr,
                        "ntr_name": ntr_names.get(ntr, f"NTR {ntr}"),
                        "ntt": ntt,
                        "ntt_name": ntt_names.get(ntt, f"NTT {ntt}"),
                        "bass_on": bass_on,
                        "high_key": int(raw_zone[2]),
                        "note_low_limit": int(raw_zone[3]),
                        "note_high_limit": int(raw_zone[4]),
                        "rtr": int(raw_zone[5]),
                        "rtr_name": rtr_names.get(int(raw_zone[5]), f"RTR {raw_zone[5]}"),
                    }
                    record["zones"].append(zone)
                    # NTR Guitar e uma regra da zona, nao do byte de divisao.
                    if ntr == 2 and zone_active[zone_name]:
                        guitar_rules.append({**record, "guitar_zone": zone_name, "guitar_parameters": zone.copy()})
            elif child_tag == "Ctab" and len(child_body) >= 26:
                ntr = int(child_body[20])
                ntt_raw = int(child_body[21])
                record["zones"].append({
                    "range": "all",
                    "ntr": ntr,
                    "ntr_name": ntr_names.get(ntr, f"NTR {ntr}"),
                    "ntt": ntt_raw & 0x7F,
                    "ntt_name": ntt_names.get(ntt_raw & 0x7F, f"NTT {ntt_raw & 0x7F}"),
                    "bass_on": bool(ntt_raw & 0x80),
                    "high_key": int(child_body[22]),
                    "note_low_limit": int(child_body[23]),
                    "note_high_limit": int(child_body[24]),
                    "rtr": int(child_body[25]),
                    "rtr_name": rtr_names.get(int(child_body[25]), f"RTR {child_body[25]}"),
                })
                if ntr == 2:
                    guitar_rules.append({**record, "guitar_zone": "all", "guitar_parameters": record["zones"][0].copy()})

            channel_records.append(record)

            for section_name in section_names:
                section_map = section_channel_maps.setdefault(section_name, {})
                previous = section_map.get(source_channel)
                if previous is not None and previous != destination_channel:
                    warnings.append(
                        f"Mapeamento duplicado para o canal de origem {source_channel + 1} em {section_name}; foi mantido o primeiro destino."
                    )
                    continue
                section_map[source_channel] = destination_channel
                names_map = section_part_names.setdefault(section_name, {})
                names_map[destination_number] = default_part_name

                # Para previa MIDI direta no PSR-E483, cada canal de origem
                # precisa continuar independente. O destino Ctb2 descreve a
                # parte do motor Style; nao deve ser usado para fundir fontes
                # que podem conter timbres/vozes diferentes.
                source_names_map = section_source_part_names.setdefault(section_name, {})
                source_channel_number = source_channel + 1
                previous_source_name = source_names_map.get(source_channel_number)
                if previous_source_name and previous_source_name != effective_part_name:
                    warnings.append(
                        f"Canal de origem {source_channel_number} possui nomes de parte diferentes em {section_name}; "
                        "foi mantido o primeiro nome."
                    )
                else:
                    source_names_map[source_channel_number] = effective_part_name

    return {
        "sections": sections,
        "cseg_count": cseg_count,
        "ctab_count": ctab_count,
        "ctb2_count": ctb2_count,
        "section_channel_maps": section_channel_maps,
        "section_part_names": section_part_names,
        "section_source_part_names": section_source_part_names,
        "channel_records": channel_records,
        "guitar_rules": guitar_rules,
        "warnings": warnings,
        "valid": cseg_count > 0 and (ctab_count + ctb2_count) > 0,
    }


def read_sff2_file(path: Path) -> dict:
    """Analisa um STY SFF2/SFF GE sem modificar o arquivo original."""
    path = Path(path)
    raw, midi_format, track_count, division, chunks, events, records, versions = _read_midi_container(path)

    if "SFF2" not in versions:
        if "SFF1" in versions:
            raise ValueError("O arquivo esta marcado como SFF1, nao como SFF2/SFF GE.")
        raise ValueError("Marcador SFF2 nao encontrado na faixa MIDI.")

    if not records:
        raise ValueError("Nenhum marcador de secao Yamaha foi encontrado na faixa MIDI.")

    section_names = [item["name"] for item in records]
    duplicates = sorted({name for name in section_names if section_names.count(name) > 1})
    if duplicates:
        raise ValueError("Marcadores de secao duplicados: " + ", ".join(duplicates) + ".")

    for index in range(len(records) - 1):
        if records[index + 1]["tick"] <= records[index]["tick"]:
            raise ValueError("Existe secao com duracao zero ou marcadores MIDI fora de ordem.")

    end_ticks = [
        event["tick"] for event in events
        if event.get("kind") == "meta" and event.get("meta_type") == 0x2F
    ]
    if not end_ticks:
        raise ValueError("Marcador MIDI End of Track nao encontrado.")
    final_tick = max(end_ticks)

    tempo_value = None
    for event in events:
        if event.get("kind") == "meta" and event.get("meta_type") == 0x51 and len(event.get("payload", b"")) == 3:
            candidate = int.from_bytes(event["payload"], "big")
            if candidate > 0:
                tempo_value = candidate
                break
    tempo_found = tempo_value is not None
    if tempo_value is None:
        tempo_value = reproduzir.DEFAULT_TEMPO_US

    bpm_exact = 60_000_000.0 / tempo_value
    bpm = max(30, min(300, int(round(bpm_exact))))
    sysex_count = sum(1 for event in events if event.get("kind") == "sysex")

    audio_tags = [tag for tag, _body in chunks if tag.upper() in AUDIO_CHUNKS]
    casm_payloads = [body for tag, body in chunks if tag == "CASM"]
    warnings: list[str] = []
    casm_info = {
        "sections": set(),
        "cseg_count": 0,
        "ctab_count": 0,
        "ctb2_count": 0,
        "section_channel_maps": {},
        "section_part_names": {},
        "section_source_part_names": {},
        "channel_records": [],
        "guitar_rules": [],
        "warnings": [],
        "valid": False,
    }

    if len(casm_payloads) == 1:
        try:
            casm_info = _parse_casm_sff2(casm_payloads[0])
            warnings.extend(casm_info["warnings"])
            if not casm_info["valid"]:
                warnings.append("CASM sem Ctab/Ctb2 utilizavel; a previa usara os canais MIDI de origem sem remapeamento de parte.")
        except Exception as error:
            warnings.append(f"Nao foi possivel interpretar integralmente o CASM: {error}")
    elif not casm_payloads:
        warnings.append("CASM ausente. A previa tentara usar os canais MIDI de origem sem remapeamento de partes.")
    else:
        warnings.append(f"Foram encontrados {len(casm_payloads)} blocos CASM; mapeamento de partes ignorado por ambiguidade.")

    midi_section_names = set(section_names)
    casm_section_names = set(casm_info.get("sections", set()))
    if casm_section_names:
        available = midi_section_names.intersection(casm_section_names)
        missing_casm = midi_section_names - casm_section_names
        missing_midi = casm_section_names - midi_section_names
        if missing_casm:
            warnings.append("Secoes com marcador MIDI, mas sem declaracao correspondente no CASM: " + ", ".join(sorted(missing_casm)) + ".")
        if missing_midi:
            warnings.append("Secoes declaradas no CASM, mas sem marcador MIDI: " + ", ".join(sorted(missing_midi)) + ".")
    else:
        available = midi_section_names

    available_sections = [name for name in reproduzir.SECTION_ORDER if name in available]
    if not available_sections:
        raise ValueError("Nao ha secoes reconhecidas simultaneamente no MIDI e no CASM.")

    section_maps = casm_info.get("section_channel_maps", {})
    missing_maps = [name for name in available_sections if not section_maps.get(name)]
    if missing_maps:
        warnings.append("Sem mapeamento Ctb2/Ctab para: " + ", ".join(missing_maps) + ". A previa manterá os canais de origem nessas secoes.")

    if audio_tags:
        warnings.append(
            "Blocos de audio/amostras encontrados (" + ", ".join(audio_tags) + "). "
            "Esta previa reproduz somente os eventos MIDI; as partes de audio nao serao ouvidas."
        )
    if sysex_count:
        unsupported_sysex = sum(
            1 for event in events
            if event.get("kind") == "sysex"
            and event.get("status") == 0xF7
            and not bytes(event.get("data", b"")).startswith(b"\xF0")
        )
        if unsupported_sysex:
            warnings.append(
                f"Mensagens SysEx encontradas: {sysex_count}. "
                f"{unsupported_sysex} evento(s) F7 de continuacao nao puderam ser remontados automaticamente."
            )
        else:
            warnings.append(
                f"Mensagens SysEx encontradas: {sysex_count}; serao enviadas ao dispositivo no perfil Yamaha PSR-E483."
            )
    if casm_info.get("guitar_rules"):
        warnings.append(
            f"Foram identificadas {len(casm_info['guitar_rules'])} regra(s) NTR Guitar em Ctb2. "
            "A previa toca as notas registradas, mas nao simula a articulacao/transposicao de guitarra por acorde."
        )

    return {
        "path": path,
        "style_format": "SFF2",
        "style_format_label": "SFF2 / SFF GE (Guitar Edition)",
        "raw_size": len(raw),
        "midi_format": midi_format,
        "track_count": track_count,
        "division": division,
        "chunks": [tag for tag, _body in chunks],
        "events": events,
        "records": records,
        "available_sections": available_sections,
        "casm_sections": sorted(casm_section_names),
        "cseg_count": casm_info.get("cseg_count", 0),
        "ctab_count": casm_info.get("ctab_count", 0),
        "ctb2_count": casm_info.get("ctb2_count", 0),
        "section_channel_maps": section_maps,
        "section_part_names": casm_info.get("section_part_names", {}),
        "section_source_part_names": casm_info.get("section_source_part_names", {}),
        "channel_records": casm_info.get("channel_records", []),
        "guitar_rules": casm_info.get("guitar_rules", []),
        "audio_chunks": audio_tags,
        "final_tick": final_tick,
        "base_bpm": bpm,
        "base_bpm_exact": bpm_exact,
        "tempo_us": tempo_value,
        "tempo_found": tempo_found,
        "sysex_count": sysex_count,
        "warnings": warnings,
    }


def _map_channel_events(events: list[dict], channel_map: dict[int, int], scope: str) -> list[dict]:
    mapped = []
    for original in events:
        event = clone_midi_event(original)
        event["_sff2_scope"] = scope
        if event.get("kind") == "channel":
            status = int(event["status"])
            source_channel = status & 0x0F
            destination_channel = channel_map.get(source_channel)
            if destination_channel is not None:
                event["status"] = (status & 0xF0) | int(destination_channel)
        mapped.append(event)
    return mapped


def _sysex_event_bytes(event: dict) -> bytes | None:
    """Converte evento SMF F0/F7 em uma mensagem SysEx completa F0...F7.

    O parser do reprodutor guarda apenas o corpo do evento. Mensagens F0
    completas sao recompostas aqui. Eventos F7 sem F0 inicial sao fragmentos
    e ficam fora desta primeira implementacao.
    """
    if event.get("kind") != "sysex":
        return None
    status = int(event.get("status", 0))
    data = bytes(event.get("data", b""))
    if status == 0xF0:
        message = b"\xF0" + data
        if not message.endswith(b"\xF7"):
            message += b"\xF7"
        return message
    if status == 0xF7 and data.startswith(b"\xF0"):
        message = data
        if not message.endswith(b"\xF7"):
            message += b"\xF7"
        return message
    return None


def _section_part_names(analysis: dict, section_name: str) -> dict[int, str]:
    names = analysis.get("section_part_names", {}).get(section_name, {})
    if names:
        return {int(channel): str(name) for channel, name in names.items()}

    # Fallback para arquivos cujo CASM possui Ctab/Ctb2 incompleto.
    result = {}
    for record in analysis.get("channel_records", []):
        if section_name in record.get("sections", []):
            channel = record.get("destination_channel_number")
            if channel:
                result[int(channel)] = str(record.get("destination_part_name") or record.get("part_name"))
    return result


def _event_to_gm_after_casm(event: dict) -> Optional[int]:
    """Converte evento que ja foi roteado pelo Ctb2 para canais GM.

    Os canais destino Yamaha 9-16 ja foram aplicados antes desta funcao.
    Por isso nao se deve chamar event_to_gm_message(), que espera canais
    de origem SFF1 e faria um segundo mapeamento incorreto.
    """
    if event.get("kind") != "channel":
        return None
    status = int(event["status"])
    message_type = status & 0xF0
    source_channel = status & 0x0F  # canal destino Yamaha, base zero
    destination_to_gm = {
        8: 9,   # Rhythm Sub -> canal 10 GM
        9: 9,   # Rhythm Main -> canal 10 GM
        10: 1,  # Bass -> canal 2 GM
        11: 2,  # Chord 1 -> canal 3 GM
        12: 3,  # Chord 2 -> canal 4 GM
        13: 4,  # Pad -> canal 5 GM
        14: 5,  # Phrase 1 -> canal 6 GM
        15: 6,  # Phrase 2 -> canal 7 GM
    }
    target_channel = destination_to_gm.get(source_channel, source_channel)
    data = list(event.get("data", b""))

    # GM usa canal 10 para percussao; nao envia Program Change de bateria.
    if message_type == 0xC0 and target_channel == 9:
        return None

    # Normaliza Bank Select nos canais Style mapeados para bancos GM.
    if message_type == 0xB0 and source_channel in destination_to_gm and data and data[0] in (0, 32):
        data[1] = 0

    data1 = data[0] if len(data) >= 1 else 0
    data2 = data[1] if len(data) >= 2 else 0
    target_status = message_type | target_channel
    return target_status | (data1 << 8) | (data2 << 16)


def build_sff2_playback_plan(
    analysis: dict,
    section_name: str,
    target_bpm: int,
    profile: str = "psr_e483",
    remap_voices: bool = True,
    reduction_percent: int = 0,
    voice_overrides: dict | None = None,
    channel_volumes: dict | None = None,
) -> dict:
    """Prepara uma secao SFF2 para previa direta no gerador MIDI.

    PSR-E483: preserva os canais MIDI de origem para nao fundir fontes distintas
    que o Ctb2 encaminha para a mesma parte Style. Usa Ctb2 para identificar
    a funcao de cada fonte e selecionar o timbre equivalente.

    Windows GM: aplica o destino Ctb2 e depois converte esse destino para GM.
    """
    profile = str(profile).strip().lower()
    if profile not in ("windows_gm", "psr_e483"):
        raise ValueError("Perfil de reproducao desconhecido.")

    events = analysis["events"]
    records = analysis["records"]
    record_index = next(
        (i for i, record in enumerate(records) if record["name"] == section_name),
        None,
    )
    if record_index is None:
        raise ValueError(f"A secao {section_name} nao foi encontrada no arquivo SFF2.")

    record = records[record_index]
    start_index = int(record["index"])
    start_tick = int(record["tick"])
    if record_index + 1 < len(records):
        end_index = int(records[record_index + 1]["index"])
        end_tick = int(records[record_index + 1]["tick"])
    else:
        end_index = len(events)
        end_tick = int(analysis["final_tick"])
    if end_tick <= start_tick:
        raise ValueError(f"A secao {section_name} possui duracao nula ou invalida.")

    first_section_index = min(int(item["index"]) for item in records)
    casm_channel_map = analysis.get("section_channel_maps", {}).get(section_name, {})
    destination_part_names = _section_part_names(analysis, section_name)
    source_part_names = analysis.get("section_source_part_names", {}).get(section_name, {})

    if profile == "psr_e483" and source_part_names:
        # Saida direta: conserva canais de origem e os timbres independentes.
        # Ctb2 continua sendo usado para identificar a funcao de cada canal.
        output_channel_map = {}
        part_names = {int(ch): str(name) for ch, name in source_part_names.items()}
        mapped_channel_numbers = sorted(part_names)
        route_mode = "Canais MIDI de origem preservados"
    else:
        # Windows GM usa os canais de destino Style e faz uma unica conversao
        # para os canais General MIDI correspondentes.
        output_channel_map = dict(casm_channel_map)
        part_names = destination_part_names
        mapped_channel_numbers = sorted({int(ch) + 1 for ch in output_channel_map.values()})
        route_mode = "Mapeamento Ctb2 para destinos Style"

    combined = _map_channel_events(events[:first_section_index], output_channel_map, "prefix")
    combined.extend(_map_channel_events(events[start_index:end_index], output_channel_map, "section"))

    remapped_voices = []
    if profile == "psr_e483" and remap_voices:
        combined, remapped_voices = map_style_events_for_e483(
            combined,
            channels=mapped_channel_numbers or range(1, 17),
            part_names_by_channel=part_names,
        )

    if profile == "psr_e483":
        combined = apply_voice_overrides(combined, voice_overrides)
        combined = apply_channel_volume_adjustments(combined, channel_volumes)

    if int(reduction_percent) > 0:
        combined = apply_cc7_reduction(
            combined,
            int(reduction_percent),
            channels=mapped_channel_numbers or range(1, 17),
        )

    if profile == "windows_gm":
        message_converter = _event_to_gm_after_casm
        prefix_actions = []
        gm_channels = sorted({
            target for source, target in {
                8: 9, 9: 9, 10: 1, 11: 2, 12: 3, 13: 4, 14: 5, 15: 6
            }.items() if source in output_channel_map.values()
        })
        # Inicializa os canais GM utilizados; inclui canal 10 para ambos os ritmos.
        if 8 in output_channel_map.values() or 9 in output_channel_map.values():
            gm_channels = sorted(set(gm_channels) | {9})
        for channel in gm_channels:
            prefix_actions.append(("short", 0xB0 | channel | (0 << 8) | (0 << 16)))
            prefix_actions.append(("short", 0xB0 | channel | (32 << 8) | (0 << 16)))
    else:
        message_converter = reproduzir.event_to_yamaha_message
        prefix_actions = []

    unsupported_sysex = 0
    for event in combined:
        if event.get("_sff2_scope") != "prefix":
            continue
        if event.get("kind") == "sysex":
            if profile == "psr_e483":
                sysex = _sysex_event_bytes(event)
                if sysex is not None:
                    prefix_actions.append(("sysex", sysex))
                else:
                    unsupported_sysex += 1
            continue
        if event.get("kind") != "channel" or reproduzir.is_note_message(event):
            continue
        message = message_converter(event)
        if message is not None:
            prefix_actions.append(("short", message))

    division = int(analysis["division"])
    current_tempo = reproduzir.get_tempo_before_section(events, start_index)
    previous_tick = start_tick
    elapsed = 0.0
    scheduled: list[tuple[float, str, object]] = []

    for event in combined:
        if event.get("_sff2_scope") != "section":
            continue
        tick = int(event["tick"])
        if tick < previous_tick:
            raise ValueError(f"A ordem temporal da secao {section_name} e invalida.")
        elapsed += (tick - previous_tick) * current_tempo / (division * 1_000_000.0)
        previous_tick = tick

        if event.get("kind") == "meta" and event.get("meta_type") == 0x51 and len(event.get("payload", b"")) == 3:
            new_tempo = int.from_bytes(event["payload"], "big")
            if new_tempo > 0:
                current_tempo = new_tempo
        elif event.get("kind") == "sysex":
            if profile == "psr_e483":
                sysex = _sysex_event_bytes(event)
                if sysex is not None:
                    scheduled.append((elapsed, "sysex", sysex))
                else:
                    unsupported_sysex += 1
        elif event.get("kind") == "channel":
            message = message_converter(event)
            if message is not None:
                scheduled.append((elapsed, "short", message))

    elapsed += (end_tick - previous_tick) * current_tempo / (division * 1_000_000.0)
    target_bpm = max(30, min(300, int(target_bpm)))
    original_bpm = float(analysis.get("base_bpm_exact", analysis.get("base_bpm", 120)))
    time_scale = original_bpm / target_bpm

    return {
        "section": section_name,
        "prefix": prefix_actions,
        "events": [(when * time_scale, kind, payload) for when, kind, payload in scheduled],
        "duration": max(0.05, elapsed * time_scale),
        "bpm": target_bpm,
        "profile": profile,
        "remapped_voices": remapped_voices,
        "volume_reduction_percent": int(reduction_percent),
        "channel_map": dict(casm_channel_map),
        "part_names": dict(part_names),
        "channel_route_mode": route_mode,
        "channel_map_missing": not bool(casm_channel_map),
        "source_channels_preserved": profile == "psr_e483" and bool(source_part_names),
        "source_channel_part_names": dict(source_part_names),
        "sysex_prefix_count": sum(1 for kind, _ in prefix_actions if kind == "sysex"),
        "sysex_section_count": sum(1 for _when, kind, _payload in scheduled if kind == "sysex"),
        "unsupported_sysex_count": unsupported_sysex,
        "output_note_channels": sorted({
            ((payload & 0x0F) + 1)
            for _when, kind, payload in scheduled
            if kind == "short" and (payload & 0xF0) in (0x80, 0x90)
        }),
        "output_note_event_count": sum(
            1 for _when, kind, payload in scheduled
            if kind == "short" and (payload & 0xF0) in (0x80, 0x90)
        ),
        "output_note_on_counts_by_channel": {
            channel: count for channel, count in sorted(
                Counter(
                    ((payload & 0x0F) + 1)
                    for _when, kind, payload in scheduled
                    if kind == "short"
                    and (payload & 0xF0) == 0x90
                    and ((payload >> 16) & 0x7F) > 0
                ).items()
            )
        },
    }


class SFF2ReproducerFrame(reproduzir.ReproducerFrame):
    """Reutiliza interface acessivel, dispositivos MIDI e worker do player SFF1."""

    def __init__(
        self, analysis: Optional[dict] = None, on_home=None, on_converter=None,
        on_adjustments=None, track_adjustments=None, playback_preferences=None,
    ):
        if not isinstance(analysis, dict) or analysis.get("style_format") != "SFF2":
            raise ValueError("SFF2ReproducerFrame precisa receber uma analise SFF2 valida.")
        super().__init__(
            analysis=analysis, on_home=on_home, on_converter=on_converter,
            on_adjustments=on_adjustments, track_adjustments=track_adjustments,
            playback_preferences=playback_preferences,
        )
        self.SetTitle("Reprodutor Yamaha STY - SFF2 / SFF GE - Previa acessivel com NVDA")
        self.playback_mode_note.SetLabel(
            "Modo SFF2/SFF GE: no perfil PSR-E483, os canais MIDI de origem sao preservados "
            "para evitar fundir camadas que compartilham um destino Ctb2. O Ctb2 identifica a funcao das partes. "
            "Main repete em loop; as demais secoes tocam uma vez. A previa nao aplica NTR/NTT/RTR em tempo real."
        )
        self.playback_mode_note.SetName(
            "No perfil PSR-E483, a previa preserva canais MIDI de origem e usa Ctb2 para identificar partes; nao simula transposicao dinamica de acordes."
        )
        self.playback_mode_note.Wrap(900)
        warnings = analysis.get("warnings", [])
        if warnings:
            self.status.SetLabel("Arquivo SFF2 carregado. Avisos: " + " ".join(warnings))
        else:
            self.status.SetLabel("Arquivo SFF2 carregado. Mapeamentos Ctb2 identificados.")
        self.status.Wrap(900)
        self._install_sff2_diagnostics()
        self.update_play_controls()

    def update_play_controls(self):
        super().update_play_controls()
        converter_button = getattr(self, "converter_button", None)
        if converter_button is not None:
            converter_button.SetLabel("Ir para conversor SFF2/SFG")
            converter_button.SetName(
                "Abrir o conversor SFF2/SFF GE para PSR-E483 com o arquivo atual"
            )
            converter_button.SetToolTip(
                "Abre o conversor SFF2/SFF GE. As escolhas de timbres e volumes sao preservadas."
            )
            converter_button.Enable(not self.worker_is_running())

    def on_go_converter(self, event):
        # Usa a navegacao da classe-base. O init.py encaminha SFF2 ao modulo
        # converter_sff2_sfg.py e preserva as alteracoes mantidas em memoria.
        super().on_go_converter(event)

    def _install_sff2_diagnostics(self):
        """Adiciona um campo de diagnostico nativo, somente leitura e acessivel."""
        panel = next((child for child in self.GetChildren() if isinstance(child, wx.Panel)), None)
        if panel is None or panel.GetSizer() is None:
            return
        main_sizer = panel.GetSizer()
        label = wx.StaticText(panel, label="DIAGNOSTICO SFF2 - PARTES, REGRAS Ctb2 E TIMBRES")
        label.SetName("Titulo do diagnostico SFF2")
        self.sff2_diagnostics = wx.TextCtrl(
            panel,
            value=self._format_sff2_diagnostics(),
            style=wx.TE_MULTILINE | wx.TE_READONLY | wx.HSCROLL,
            size=(-1, 155),
        )
        self.sff2_diagnostics.SetName(
            "Diagnostico acessivel das partes, canais de destino, zonas NTR NTT RTR, SysEx e timbres substituidos"
        )
        main_sizer.Add(label, 0, wx.LEFT | wx.RIGHT | wx.TOP, 10)
        main_sizer.Add(self.sff2_diagnostics, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)
        panel.Layout()
        self.Layout()
        reproduzir.apply_dark_theme(label)
        reproduzir.apply_dark_theme(self.sff2_diagnostics)

    def _format_sff2_diagnostics(self, plans=None) -> str:
        analysis = self.analysis or {}
        lines = [
            f"Arquivo: {Path(analysis['path']).name if analysis.get('path') else 'STY SFF2'}",
            f"Mensagens SysEx encontradas: {analysis.get('sysex_count', 0)}.",
            f"Estrutura CASM: {analysis.get('cseg_count', 0)} CSEG, "
            f"{analysis.get('ctb2_count', 0)} Ctb2 e {analysis.get('ctab_count', 0)} Ctab.",
            "",
            "MAPEAMENTO DE PARTES E REGRAS Ctb2:",
        ]
        records = analysis.get("channel_records", [])
        preferred = [r for r in records if "Main A" in r.get("sections", []) and r.get("tag") == "Ctb2"]
        if not preferred:
            preferred = [r for r in records if r.get("tag") == "Ctb2"]
        if not preferred:
            lines.append("Nenhuma tabela Ctb2 detalhada foi identificada; verifique os avisos da analise.")
        else:
            for item in preferred:
                lines.append(
                    f"Origem MIDI {item['source_channel_number']} ({item['part_name']}) -> "
                    f"destino Style {item['destination_channel_number']} ({item.get('destination_part_name', 'parte desconhecida')})."
                )
                if "middle_low_note" in item:
                    lines.append(
                        f"  Divisao das notas: baixa abaixo de {item['middle_low_note']}; "
                        f"media {item['middle_low_note']} a {item['middle_high_note']}; "
                        f"alta acima de {item['middle_high_note']}."
                    )
                for zone in item.get("zones", []):
                    lines.append(
                        f"  Zona {zone['range']} ({'ativa' if zone.get('active', True) else 'inativa'}): NTR {zone['ntr']} ({zone['ntr_name']}), "
                        f"NTT {zone['ntt']} ({zone['ntt_name']}), "
                        f"RTR {zone['rtr']} ({zone['rtr_name']}), "
                        f"limites MIDI {zone['note_low_limit']} a {zone['note_high_limit']}, "
                        f"High Key {zone['high_key']}, Bass {'ligado' if zone['bass_on'] else 'desligado'}."
                    )
        if analysis.get("guitar_rules"):
            lines.extend(["", f"Regras NTR Guitar identificadas: {len(analysis['guitar_rules'])} zona(s)."])
        else:
            lines.extend(["", "Nenhuma regra NTR Guitar foi identificada nas tabelas interpretadas."])

        if plans:
            lines.extend(["", "PREVIA - MAPEAMENTO E SUBSTITUICOES DE TIMBRES:"])
            plan = plans[0]
            lines.append(f"Secao: {plan['section']}; perfil: {plan['profile']}.")
            lines.append(f"Roteamento de canais: {plan.get('channel_route_mode', 'nao informado')}.")
            lines.append(
                f"Eventos de nota programados: {plan.get('output_note_event_count', 0)}; "
                f"canais de saida: {', '.join(map(str, plan.get('output_note_channels', []))) or 'nenhum'}."
            )
            note_counts = plan.get("output_note_on_counts_by_channel", {})
            part_names_for_report = plan.get("source_channel_part_names") or plan.get("part_names", {})
            if note_counts:
                part_counts = []
                for channel, count in note_counts.items():
                    part_name = part_names_for_report.get(channel, part_names_for_report.get(str(channel), ""))
                    label = f"{channel} ({part_name})" if part_name else str(channel)
                    part_counts.append(f"canal {label}: {count} nota(s)")
                lines.append("Notas acionadas por parte: " + "; ".join(part_counts) + ".")
            lines.append(
                f"SysEx programadas: {plan.get('sysex_prefix_count', 0)} no prefixo e "
                f"{plan.get('sysex_section_count', 0)} dentro da secao."
            )
            if plan.get("unsupported_sysex_count"):
                lines.append(
                    f"Aviso: {plan['unsupported_sysex_count']} fragmento(s) SysEx nao remontado(s)."
                )
            changes = plan.get("remapped_voices", [])
            if not changes:
                lines.append("Nenhum Program Change precisou de substituicao nesta secao.")
            else:
                for change in changes:
                    lines.append(
                        f"Canal {change.get('channel')}, {change.get('part_name', 'parte')}: "
                        f"origem MSB {change['source_msb']}/LSB {change['source_lsb']}/PC {change['program']} "
                        f"({change['source_name']}) -> destino MSB {change['target_msb']}/LSB {change['target_lsb']}/"
                        f"PC {change['target_program']} ({change['target_name']})."
                    )
        lines.extend([
            "",
            "Observacao: esta previa reproduz as notas gravadas e envia as configuracoes SysEx. "
            "Ainda nao executa a transposicao dinamica por acordes do motor Style do teclado.",
        ])
        return "\n".join(lines)

    def playback_worker(
        self,
        plans: list[dict],
        repeat_one: bool,
        stop_event: threading.Event,
        playback_token: int,
    ):
        """Worker SFF2 que envia SysEx longas e mensagens MIDI curtas na ordem."""
        error_text = None
        try:
            output = self.midi_output
            if output is None:
                raise RuntimeError("A saida MIDI foi fechada antes da reproducao.")

            for plan_index, plan in enumerate(plans):
                if stop_event.is_set():
                    break
                wx.CallAfter(
                    self.set_worker_status,
                    playback_token,
                    f"Tocando: {reproduzir.SECTION_LABELS.get(plan['section'], plan['section'])}.",
                )

                # Reenvia a configuracao inicial antes de cada secao comparada.
                output.all_notes_off()
                for action_kind, payload in plan["prefix"]:
                    if stop_event.is_set():
                        break
                    if action_kind == "sysex":
                        if not hasattr(output, "send_sysex"):
                            raise RuntimeError("A saida MIDI nao oferece envio de mensagens SysEx longas.")
                        output.send_sysex(payload)
                    else:
                        output.send(payload)
                if stop_event.is_set():
                    break

                repeat_this = repeat_one and len(plans) == 1
                while not stop_event.is_set():
                    start_time = time.monotonic()
                    for event_time, event_kind, payload in plan["events"]:
                        wait_time = start_time + event_time - time.monotonic()
                        if wait_time > 0 and stop_event.wait(wait_time):
                            break
                        if stop_event.is_set():
                            break
                        if event_kind == "sysex":
                            if not hasattr(output, "send_sysex"):
                                raise RuntimeError("A saida MIDI nao oferece envio de mensagens SysEx longas.")
                            output.send_sysex(payload)
                        else:
                            output.send(payload)

                    if stop_event.is_set():
                        break
                    remaining = start_time + plan["duration"] - time.monotonic()
                    if remaining > 0 and stop_event.wait(remaining):
                        break
                    if not repeat_this:
                        break
                    output.all_notes_off()

                output.all_notes_off()
                if stop_event.is_set():
                    break
                if plan_index < len(plans) - 1 and stop_event.wait(0.25):
                    break

        except Exception as error:
            error_text = str(error)
        finally:
            try:
                if self.midi_output is not None:
                    self.midi_output.all_notes_off()
            except Exception:
                pass
            if not self.closing:
                wx.CallAfter(self.playback_finished, error_text, playback_token)

    def start_playback(
        self,
        section_names: list[str],
        active_section_name: Optional[str] = None,
    ):
        if self.analysis is None:
            raise RuntimeError("Nenhum arquivo SFF2 foi carregado.")
        self._invalidate_finished_worker()
        if self.worker_is_running():
            raise RuntimeError("Ja existe uma reproducao em andamento.")

        self.ensure_midi_output()
        bpm = self.bpm_spin.GetValue()
        profile = self.get_playback_profile()
        reduction = self.volume_spin.GetValue()
        remap = self.remap_voice_check.GetValue()
        plans = [
            build_sff2_playback_plan(
                self.analysis,
                name,
                bpm,
                profile=profile,
                remap_voices=remap,
                reduction_percent=reduction,
                voice_overrides=self.track_adjustments.get("voice_overrides", {}),
                channel_volumes=self.track_adjustments.get("channel_volumes", {}),
            )
            for name in section_names
        ]
        if not plans:
            raise RuntimeError("Nao ha secoes SFF2 disponiveis para reproduzir.")

        if hasattr(self, "sff2_diagnostics"):
            self.sff2_diagnostics.SetValue(self._format_sff2_diagnostics(plans))

        repeat_main = len(section_names) == 1 and section_names[0] in reproduzir.MAIN_SECTIONS
        self.playback_token += 1
        playback_token = self.playback_token
        self.stop_event = threading.Event()
        self.active_section_name = active_section_name
        self.player_thread = threading.Thread(
            target=self.playback_worker,
            args=(plans, repeat_main, self.stop_event, playback_token),
            daemon=True,
            name="YamahaSFF2Playback",
        )
        self.player_thread.start()

        label = reproduzir.SECTION_LABELS.get(section_names[0], section_names[0])
        if len(section_names) == 1 and repeat_main:
            message = f"Tocando {label} em loop continuo."
        elif len(section_names) == 1:
            message = f"Tocando {label} uma vez."
        else:
            message = "Audicao comparativa SFF2: secoes em sequencia."

        profile_label = "PSR-E483" if profile == "psr_e483" else "Windows GM"
        map_warning = " Há secao(oes) sem mapeamento Ctb2; canais de origem foram mantidos." if any(p["channel_map_missing"] for p in plans) else ""
        route_note = " No perfil PSR-E483, os canais de origem foram preservados para evitar fundir partes." if profile == "psr_e483" else ""
        sysex_total = sum(p.get("sysex_prefix_count", 0) + p.get("sysex_section_count", 0) for p in plans)
        sysex_note = f" {sysex_total} mensagem(ns) SysEx serao enviadas." if profile == "psr_e483" and sysex_total else ""
        unsupported_note = " Ha fragmentos SysEx que nao puderam ser remontados." if any(p.get("unsupported_sysex_count", 0) for p in plans) else ""
        self.status.SetLabel(
            f"{message} Perfil: {profile_label}. Reducao CC7: {reduction}%.{route_note}{map_warning}{sysex_note}{unsupported_note}"
        )
        self.SetStatusText(f"Previa SFF2 iniciada pelo perfil {profile_label}.")
        self.update_play_controls()


if __name__ == "__main__":
    app = wx.App(False)
    wx.MessageBox(
        "O reprodutor SFF2 integrado deve ser aberto pelo init.py.\n\n"
        "Carregue um arquivo STY na tela inicial para iniciar a previa.",
        "Yamaha STY SFF2",
        wx.OK | wx.ICON_INFORMATION,
    )
