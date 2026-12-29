# -*- coding: utf-8 -*-
"""Conversor experimental SFF2 / SFF GE para Yamaha PSR-E483.

Converte uma selecao de secoes SFF2 para uma estrutura SFF1 de duas Main.
A conversao e deliberadamente conservadora:
- nao converte estilos com blocos de audio/amostras incorporados;
- transforma Ctb2 em Ctab usando a zona media, descartando as zonas baixa/alta;
- preserva eventos MIDI de todas as partes nas secoes Fill, alem das partes Main;
- mapeia canais por secao, permitindo que um canal de origem alimente partes distintas;
- converte regras NTR Guitar para Root Fixed / NTT Bypass quando autorizado;
- remapeia os canais MIDI de origem para os canais Yamaha de destino 9-16 por secao;
- aplica a mesma tabela compartilhada de timbres e os ajustes individuais
  mantidos por init.py / ajusta_timbres.py.

A conversao perde recursos SFF GE que nao existem em SFF1. O arquivo original
nunca e alterado. O modulo e separado de converte.py porque a estrutura Ctb2
nao pode ser tratada como um Ctab SFF1 sem conversao especifica.
"""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import re
import struct
import wx

import reproduzir
import reprodutor_sff2
import converte  # reutiliza a codificacao SMF e a construcao dos chunks binarios
from yamaha_timbres import (
    map_style_events_for_e483,
    extract_style_track_inventory,
    apply_voice_overrides,
    apply_channel_volume_adjustments,
    apply_cc7_reduction,
    clone_midi_event,
)


OUTPUT_FOLDER_NAME = "Convertidos_PSRE483"
DEFAULT_REDUCTION_PERCENT = 50
INTRO_ORDER = ["Intro A", "Intro B", "Intro C"]
MAIN_ORDER = ["Main A", "Main B", "Main C", "Main D"]
FILL_ORDER = ["Fill In AA", "Fill In BB", "Fill In CC", "Fill In DD"]
ENDING_ORDER = ["Ending A", "Ending B", "Ending C"]
FILL_NAMES = set(FILL_ORDER)
AUDIO_CHUNKS = set(reprodutor_sff2.AUDIO_CHUNKS)

DARK_COLORS = {
    "window": wx.Colour(18, 22, 29),
    "panel": wx.Colour(24, 29, 38),
    "surface": wx.Colour(31, 38, 49),
    "field": wx.Colour(13, 17, 23),
    "text": wx.Colour(238, 242, 247),
    "muted": wx.Colour(190, 199, 211),
}


def apply_dark_theme(window):
    """Aplica tema escuro sem substituir a pintura nativa de checkboxes/expansores."""
    native = isinstance(window, (wx.CheckBox, wx.CollapsiblePane))
    try:
        if native:
            window.SetBackgroundColour(wx.NullColour)
            window.SetForegroundColour(wx.NullColour)
        else:
            window.SetBackgroundColour(DARK_COLORS["panel"])
            window.SetForegroundColour(DARK_COLORS["text"])
            if isinstance(window, wx.Frame):
                window.SetBackgroundColour(DARK_COLORS["window"])
            elif isinstance(window, wx.TextCtrl):
                window.SetBackgroundColour(DARK_COLORS["field"])
            elif isinstance(window, wx.Button):
                window.SetBackgroundColour(DARK_COLORS["surface"])
            elif isinstance(window, wx.SpinCtrl):
                window.SetBackgroundColour(DARK_COLORS["field"])
            elif isinstance(window, wx.Choice):
                window.SetBackgroundColour(DARK_COLORS["field"])
    except (AttributeError, RuntimeError):
        pass
    try:
        children = window.GetChildren()
    except (AttributeError, RuntimeError):
        children = []
    for child in children:
        apply_dark_theme(child)
    try:
        window.Refresh()
    except (AttributeError, RuntimeError):
        pass


def _decode_sdec(children):
    for tag, body in children:
        if tag == "Sdec":
            raw = body.decode("latin-1", errors="replace").strip("\x00 \t\r\n")
            names = []
            for item in re.split(r"[,;]+", raw):
                section = reproduzir.canonical_section(item)
                if section and section not in names:
                    names.append(section)
            return names
    return []


def _active_guitar_zone(body: bytes) -> list[str]:
    if len(body) < 40:
        return []
    low_boundary = int(body[20])
    high_boundary = int(body[21])
    active = {
        "low": low_boundary > 0,
        "middle": True,
        "high": high_boundary < 127,
    }
    found = []
    for name, offset in (("low", 22), ("middle", 28), ("high", 34)):
        if active[name] and int(body[offset]) == 2:
            found.append(name)
    return found


def ctb2_to_ctab(body: bytes, flatten_guitar: bool = True) -> tuple[bytes, list[str]]:
    """Converte um Ctb2 de 47 bytes para Ctab SFF1 de 27 bytes.

    Ctab compartilha os primeiros 20 bytes com Ctb2. O bloco SFF1 usa uma
    unica regra de transposicao; por isso e aproveitada a zona media (28-33).
    As zonas baixa/alta e os bytes especificos SFF GE deixam de existir.
    """
    if len(body) < 40:
        raise ValueError(
            f"Ctb2 possui apenas {len(body)} bytes; sao necessarios pelo menos 40 para converter."
        )
    warnings = []
    zone = bytearray(body[28:34])
    guitar_zones = _active_guitar_zone(body)
    if guitar_zones:
        warnings.append(
            "Regra Guitar ativa nas zonas " + ", ".join(guitar_zones) +
            "; zonas baixa/alta nao podem ser preservadas em SFF1."
        )
    if int(zone[0]) == 2:
        if not flatten_guitar:
            raise ValueError(
                "A zona media usa NTR Guitar. Marque a opcao para simplificar regras Guitar "
                "ou escolha outra secao/tabela."
            )
        # SFF1 nao possui NTR Guitar. Usa Root Fixed + NTT Bypass. Preserva
        # apenas o bit Bass On da NTT raw, se estiver definido.
        zone[0] = 1
        zone[1] = int(zone[1]) & 0x80
        warnings.append(
            "NTR Guitar da zona media convertido para Root Fixed / NTT Bypass; "
            "articulacoes e transposicao especifica de guitarra serao perdidas."
        )
    # SFF1 Ctab: 20 bytes comuns + NTR/NTT/HighKey/NoteLow/NoteHigh/RTR + Special ID.
    output = bytearray(body[:20])
    output.extend(zone)
    output.append(0)  # sem identificador de recurso especial SFF GE
    # Na saida SFF1, o MIDI e roteado para o canal de destino Yamaha 9-16.
    # O campo source channel precisa acompanhar a remapeacao feita na faixa.
    output[0] = int(body[9])
    return bytes(output), warnings


def _selected_drum_source_channels(analysis: dict, section_name: str) -> set[int]:
    channels = set()
    for record in analysis.get("channel_records", []):
        if section_name not in record.get("sections", []):
            continue
        if record.get("tag") not in ("Ctb2", "Ctab"):
            continue
        try:
            destination = int(record.get("destination_channel"))
            source = int(record.get("source_channel"))
        except (TypeError, ValueError):
            continue
        if destination in (8, 9):
            channels.add(source)
    return channels


def _source_to_destination_map(analysis: dict, selected_sections: list[str]) -> dict[int, set[int]]:
    """Retorna todos os destinos usados por cada canal nas secoes selecionadas.

    Um Style SFF2 pode reutilizar o mesmo canal MIDI de origem como partes
    diferentes em secoes distintas. Isso nao e, por si so, um conflito: o
    remapeamento e feito por secao durante a exportacao.
    """
    result: dict[int, set[int]] = defaultdict(set)
    for section in selected_sections:
        mapping = analysis.get("section_channel_maps", {}).get(section, {})
        for source, destination in mapping.items():
            result[int(source)].add(int(destination))
    return {source: set(destinations) for source, destinations in result.items()}


def _apply_section_channel_mapping(events: list[dict], source_destinations: dict[int, set[int]], analysis: dict) -> list[dict]:
    """Mapeia eventos MIDI para os canais Style SFF1, respeitando cada secao."""
    output = []
    section_maps = analysis.get("section_channel_maps", {})
    for event in events:
        if event.get("kind") != "channel":
            cloned = clone_midi_event(event)
            cloned.pop("_source_section", None)
            output.append(cloned)
            continue

        source_channel = int(event["status"]) & 0x0F
        source_section = event.get("_source_section")
        if source_section:
            destination = section_maps.get(source_section, {}).get(source_channel)
            cloned = clone_midi_event(event)
            if destination is not None:
                cloned["status"] = (int(cloned["status"]) & 0xF0) | int(destination)
            cloned.pop("_source_section", None)
            output.append(cloned)
            continue

        # Eventos de configuracao anteriores ao primeiro marcador (Bank Select,
        # Program Change e controladores) sao replicados para todos os canais
        # de destino que usam esse canal em alguma secao selecionada.
        destinations = sorted(source_destinations.get(source_channel, set()))
        if not destinations:
            cloned = clone_midi_event(event)
            cloned.pop("_source_section", None)
            output.append(cloned)
            continue
        for destination in destinations:
            cloned = clone_midi_event(event)
            cloned["status"] = (int(cloned["status"]) & 0xF0) | int(destination)
            cloned.pop("_source_section", None)
            output.append(cloned)
    return output


def _build_section_selection(
    available_sections: set[str],
    selected_intro: str | None,
    selected_main_a: str,
    selected_fill_a: str | None,
    selected_main_b: str | None,
    selected_fill_b: str | None,
    selected_ending: str | None,
):
    if not selected_main_a:
        raise ValueError("Selecione um padrao de origem para Main A do PSR-E483.")
    if selected_main_a not in MAIN_ORDER or selected_main_a not in available_sections:
        raise ValueError(f"Main A de origem indisponivel: {selected_main_a}.")
    if selected_main_b:
        if selected_main_b not in MAIN_ORDER or selected_main_b not in available_sections:
            raise ValueError(f"Main B de origem indisponivel: {selected_main_b}.")
        if selected_main_b == selected_main_a:
            raise ValueError("Main A e Main B precisam usar variacoes de origem diferentes.")
    if selected_intro and selected_intro not in available_sections:
        raise ValueError(f"Introducao indisponivel: {selected_intro}.")
    if selected_ending and selected_ending not in available_sections:
        raise ValueError(f"Finalizacao indisponivel: {selected_ending}.")
    if selected_fill_a and selected_fill_a not in available_sections:
        raise ValueError(f"Virada A indisponivel: {selected_fill_a}.")
    if selected_fill_b and selected_fill_b not in available_sections:
        raise ValueError(f"Virada B indisponivel: {selected_fill_b}.")
    if selected_fill_a and selected_fill_a not in FILL_NAMES:
        raise ValueError(f"Secao invalida para Virada A: {selected_fill_a}.")
    if selected_fill_b and selected_fill_b not in FILL_NAMES:
        raise ValueError(f"Secao invalida para Virada B: {selected_fill_b}.")
    if selected_fill_a and selected_fill_a == selected_fill_b:
        raise ValueError("Virada A e Virada B precisam ser diferentes.")
    if selected_fill_b and not selected_main_b:
        raise ValueError("Escolha um Main B de origem antes de selecionar a Virada B.")

    source_order = []
    rename_map = {}
    if selected_intro:
        source_order.append(selected_intro)
    source_order.append(selected_main_a)
    rename_map[selected_main_a] = "Main A"
    if selected_main_b:
        source_order.append(selected_main_b)
        rename_map[selected_main_b] = "Main B"
    if selected_fill_a:
        source_order.append(selected_fill_a)
        rename_map[selected_fill_a] = "Fill In AA"
    if selected_fill_b:
        source_order.append(selected_fill_b)
        rename_map[selected_fill_b] = "Fill In BB"
    if selected_ending:
        source_order.append(selected_ending)
    target_order = [rename_map.get(name, name) for name in source_order]
    return source_order, rename_map, target_order


def _copy_selected_midi_sections(
    events: list[dict],
    records: list[dict],
    final_tick: int,
    source_order: list[str],
    rename_map: dict[str, str],
    analysis: dict,
) -> tuple[list[dict], list[str]]:
    record_by_name = {item["name"]: item for item in records}
    missing = [name for name in source_order if name not in record_by_name]
    if missing:
        raise ValueError("Secoes sem marcador MIDI: " + ", ".join(missing))
    first_index = min(int(item["index"]) for item in records)
    output = []
    warnings = []
    for event in events[:first_index]:
        if event.get("kind") == "meta" and event.get("meta_type") == 0x2F:
            continue
        cloned = clone_midi_event(event)
        if cloned.get("kind") == "meta" and cloned.get("meta_type") == 0x06:
            marker = bytes(cloned.get("payload", b"")).decode("latin-1", errors="replace").strip("\x00 \t\r\n")
            if marker.upper() == "SFF2":
                cloned["payload"] = b"SFF1"
        cloned["_source_section"] = None
        output.append(cloned)

    destination_tick = int(record_by_name[source_order[0]]["tick"])
    for source_section in source_order:
        record = record_by_name[source_section]
        start_index = int(record["index"])
        start_tick = int(record["tick"])
        following = [item for item in records if int(item["index"]) > start_index]
        if following:
            next_record = min(following, key=lambda item: int(item["index"]))
            end_index = int(next_record["index"])
            end_tick = int(next_record["tick"])
        else:
            end_index = len(events)
            end_tick = int(final_tick)
        if end_tick <= start_tick:
            raise ValueError(f"A secao {source_section} tem duracao nula ou invalida.")

        target_name = rename_map.get(source_section, source_section)
        for event in events[start_index:end_index]:
            if event.get("kind") == "meta" and event.get("meta_type") == 0x2F:
                continue
            cloned = clone_midi_event(event)
            # Guarda a secao de origem ate depois dos ajustes de timbre/volume.
            # O mesmo canal de origem pode apontar para partes de destino
            # diferentes em secoes distintas de um Style SFF2.
            cloned["_source_section"] = source_section
            cloned["tick"] = destination_tick + int(event["tick"]) - start_tick
            if cloned.get("kind") == "meta" and cloned.get("meta_type") == 0x06:
                marker = bytes(cloned.get("payload", b"")).decode("latin-1", errors="replace").strip("\x00 \t\r\n")
                if reproduzir.canonical_section(marker) == source_section:
                    cloned["payload"] = target_name.encode("ascii")
            output.append(cloned)
        destination_tick += end_tick - start_tick

    output.append({
        "tick": destination_tick,
        "kind": "meta",
        "meta_type": 0x2F,
        "payload": b"",
    })
    return output, warnings


def _convert_casm_payload(
    payload: bytes,
    source_order: list[str],
    rename_map: dict[str, str],
    flatten_guitar: bool,
) -> tuple[bytes, list[str]]:
    output = bytearray()
    warnings = []
    written = set()
    for outer_tag, outer_body in reproduzir.decode_chunks(payload):
        if outer_tag != "CSEG":
            # Cntt nao e usado no estilo quando ha Ctb2 e nao deve ser levado
            # cegamente para a estrutura SFF1 de destino.
            if outer_tag == "Cntt":
                warnings.append("Bloco Cntt removido: a conversao SFF2 usa Ctb2 e exporta regras SFF1 Ctab.")
                continue
            output.extend(converte.make_chunk(outer_tag, outer_body))
            continue

        children = reproduzir.decode_chunks(outer_body)
        original_names = _decode_sdec(children)
        retained_sources = [name for name in source_order if name in original_names]
        if not retained_sources:
            continue

        # Se um CSEG agrupa Main e Fill, sao gerados CSEG separados para que
        # os nomes de secao e as tabelas de todas as partes sejam preservados.
        groups = [
            [name for name in retained_sources if name not in FILL_NAMES],
            [name for name in retained_sources if name in FILL_NAMES],
        ]
        for group_sources in groups:
            if not group_sources:
                continue
            target_names = [rename_map.get(name, name) for name in group_sources]
            new_children = []
            table_count = 0
            for child_tag, child_body in children:
                if child_tag == "Sdec":
                    new_children.append(
                        converte.make_chunk("Sdec", ",".join(target_names).encode("ascii"))
                    )
                elif child_tag == "Ctb2":
                    if len(child_body) < 40:
                        raise ValueError(
                            f"Ctb2 em {', '.join(group_sources)} possui {len(child_body)} bytes; nao pode ser convertido."
                        )
                    converted, ctb_warnings = ctb2_to_ctab(child_body, flatten_guitar=flatten_guitar)
                    warnings.extend(ctb_warnings)
                    new_children.append(converte.make_chunk("Ctab", converted))
                    table_count += 1
                elif child_tag == "Ctab":
                    if len(child_body) >= 10:
                        converted = bytearray(child_body)
                        converted[0] = converted[9]
                        new_children.append(converte.make_chunk("Ctab", bytes(converted)))
                        table_count += 1
                    else:
                        raise ValueError("Ctab encontrado com estrutura incompleta durante a conversao SFF2.")
                elif child_tag == "Cntt":
                    warnings.append("Subestrutura Cntt removida de um CSEG com Ctb2.")
                else:
                    new_children.append(converte.make_chunk(child_tag, child_body))

            if table_count == 0:
                raise ValueError(
                    "Nao restaram tabelas de partes no CASM para: " + ", ".join(target_names)
                )
            output.extend(converte.make_chunk("CSEG", b"".join(new_children)))
            written.update(group_sources)

    missing = set(source_order) - written
    if missing:
        raise ValueError(
            "O CASM convertido nao declarou todas as secoes selecionadas: "
            + ", ".join(sorted(missing))
        )
    return bytes(output), warnings


def convert_sff2_file(
    source_path,
    selected_intro=None,
    selected_main_a=None,
    selected_fill_a=None,
    selected_main_b=None,
    selected_fill_b=None,
    selected_ending=None,
    reduction_percent=DEFAULT_REDUCTION_PERCENT,
    remap_unknown_voices=True,
    flatten_guitar=True,
    track_adjustments=None,
    destination_path=None,
):
    """Gera um STY SFF1 de duas Main a partir de uma selecao SFF2/SFF GE."""
    source_path = Path(source_path)
    analysis = reprodutor_sff2.read_sff2_file(source_path)
    if analysis.get("audio_chunks"):
        raise ValueError(
            "Este arquivo possui blocos de audio/amostras ("
            + ", ".join(analysis["audio_chunks"])
            + "). A conversao desta versao nao remove audio silenciosamente. "
            "E necessario reconstruir essas partes antes de converter."
        )
    raw, midi_format, track_count, division, chunks, events, records, versions = reprodutor_sff2._read_midi_container(source_path)
    if "SFF2" not in versions or "SFF2" not in {str(v).upper() for v in versions}:
        raise ValueError("O arquivo nao esta identificado como SFF2/SFF GE.")
    if midi_format != 0 or track_count != 1 or len([1 for tag, _ in chunks if tag == "MTrk"]) != 1:
        raise ValueError("A conversao SFF2 exige MIDI formato 0 com uma faixa.")
    casm_payloads = [body for tag, body in chunks if tag == "CASM"]
    if len(casm_payloads) != 1:
        raise ValueError("O arquivo precisa conter exatamente um bloco CASM.")
    casm_payload = casm_payloads[0]
    available = set(analysis.get("available_sections", []))

    source_order, rename_map, target_order = _build_section_selection(
        available,
        selected_intro,
        selected_main_a,
        selected_fill_a,
        selected_main_b,
        selected_fill_b,
        selected_ending,
    )
    if int(reduction_percent) < 0 or int(reduction_percent) > 100:
        raise ValueError("A reducao CC7 deve ficar entre 0 e 100.")

    converted_events, midi_warnings = _copy_selected_midi_sections(
        events, records, analysis["final_tick"], source_order, rename_map, analysis
    )
    source_destinations = _source_to_destination_map(analysis, source_order)
    if not source_destinations:
        raise ValueError("Nao ha mapeamento Ctb2/Ctab de canais para as secoes selecionadas.")

    source_part_names = {}
    ambiguous_part_channels = set()
    for section in source_order:
        for channel, name in analysis.get("section_source_part_names", {}).get(section, {}).items():
            channel = int(channel)
            name = str(name)
            previous = source_part_names.get(channel)
            if previous is not None and previous != name:
                ambiguous_part_channels.add(channel)
            else:
                source_part_names[channel] = name
    source_channels = sorted(source_destinations)
    adjustments = track_adjustments or {}

    remapped_voices = []
    if remap_unknown_voices:
        safe_voice_channels = [channel + 1 for channel in source_channels if channel not in ambiguous_part_channels]
        converted_events, remapped_voices = map_style_events_for_e483(
            converted_events,
            channels=safe_voice_channels,
            part_names_by_channel=source_part_names,
        )
    converted_events = apply_voice_overrides(
        converted_events, adjustments.get("voice_overrides", {})
    )
    converted_events = apply_channel_volume_adjustments(
        converted_events, adjustments.get("channel_volumes", {})
    )
    converted_events = apply_cc7_reduction(
        converted_events,
        int(reduction_percent),
        channels=[channel + 1 for channel in source_channels],
    )

    # Remapeia depois dos ajustes, pois os ajustes individuais sao indexados
    # pelos canais originais do arquivo de origem.
    converted_events = _apply_section_channel_mapping(
        converted_events, source_destinations, analysis
    )
    new_track = converte.encode_track(converted_events)
    new_casm, casm_warnings = _convert_casm_payload(
        casm_payload, source_order, rename_map, flatten_guitar=bool(flatten_guitar)
    )

    header_length = reproduzir.read_u32(raw, 4)
    header_end = 8 + header_length
    header = raw[:header_end]
    output = bytearray(header)
    wrote_track = False
    wrote_casm = False
    for tag, body in chunks:
        if tag == "MTrk":
            output.extend(converte.make_chunk("MTrk", new_track))
            wrote_track = True
        elif tag == "CASM":
            output.extend(converte.make_chunk("CASM", new_casm))
            wrote_casm = True
        else:
            output.extend(converte.make_chunk(tag, body))
    if not wrote_track or not wrote_casm:
        raise ValueError("Nao foi possivel reconstruir os blocos MIDI e CASM.")

    if len(output) > 50 * 1024:
        raise ValueError(
            f"O arquivo convertido teria {len(output) / 1024:.1f} KB, acima do limite de 50 KB do PSR-E483. "
            "Selecione menos secoes ou utilize um estilo de origem menor."
        )

    if destination_path is None:
        output_dir = source_path.parent / OUTPUT_FOLDER_NAME
        output_dir.mkdir(parents=True, exist_ok=True)
        destination_path = output_dir / f"{source_path.stem}_SFF2_para_E483.sty"
    destination_path = Path(destination_path)
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    if destination_path.exists():
        base = destination_path.stem
        suffix = destination_path.suffix
        counter = 2
        while True:
            candidate = destination_path.with_name(f"{base}_{counter}{suffix}")
            if not candidate.exists():
                destination_path = candidate
                break
            counter += 1
    temporary = destination_path.with_suffix(destination_path.suffix + ".tmp")
    temporary.write_bytes(output)
    try:
        validated = reproduzir.read_sty_file(temporary)
        missing_sections = set(target_order) - set(validated.get("available_sections", []))
        if missing_sections:
            raise ValueError(
                "A validacao SFF1 nao encontrou todas as secoes exportadas: "
                + ", ".join(sorted(missing_sections))
            )
        temporary.replace(destination_path)
    except Exception:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    warnings = list(dict.fromkeys(midi_warnings + casm_warnings))
    if ambiguous_part_channels:
        warnings.append(
            "Timbres automaticos nao foram remapeados nos canais de origem reutilizados como partes diferentes entre secoes: "
            + ", ".join(str(channel + 1) for channel in sorted(ambiguous_part_channels))
            + ". Revise esses timbres manualmente se necessario."
        )
    warnings.append(
        "Conversao SFF2 para SFF1 com perdas: Ctb2 possui tres zonas; como Ctab SFF1 aceita uma unica regra, foi usada a zona media. As notas MIDI e as partes de todas as trilhas foram mantidas."
    )
    if any(record.get("tag") == "Ctb2" for record in analysis.get("channel_records", [])):
        warnings.append("As regras especificas de acompanhamento SFF GE que nao cabem em Ctab SFF1 nao foram preservadas.")
    return {
        "destination": destination_path,
        "source": source_path,
        "source_sections": source_order,
        "target_sections": target_order,
        "section_renames": rename_map,
        "source_to_destination_channels": {
            key + 1: sorted(value + 1 for value in destinations)
            for key, destinations in source_destinations.items()
        },
        "remapped_voices": remapped_voices,
        "volume_reduction_percent": int(reduction_percent),
        "warnings": warnings,
        "size": len(output),
    }


class SFF2ConverterFrame(wx.Frame):
    """Tela acessivel de conversao SFF2/SFF GE para PSR-E483."""

    def __init__(
        self,
        source_path=None,
        analysis=None,
        track_adjustments=None,
        playback_preferences=None,
        on_home=None,
        on_player=None,
        on_adjustments=None,
    ):
        super().__init__(
            None,
            title="Conversor Yamaha SFF2 / SFF GE para PSR-E483",
            size=(1100, 900),
        )
        self.SetMinSize((880, 700))
        self.source_path = Path(source_path) if source_path else None
        if self.source_path is None and isinstance(analysis, dict) and analysis.get("path"):
            self.source_path = Path(analysis["path"])
        if analysis is None and self.source_path is not None:
            analysis = reprodutor_sff2.read_sff2_file(self.source_path)
        if not isinstance(analysis, dict) or analysis.get("style_format") != "SFF2":
            raise ValueError("O conversor SFF2 precisa receber uma analise SFF2 valida.")
        self.analysis = analysis
        self.track_adjustments = track_adjustments if isinstance(track_adjustments, dict) else {}
        self.track_adjustments.setdefault("voice_overrides", {})
        self.track_adjustments.setdefault("channel_volumes", {})
        self.playback_preferences = playback_preferences if isinstance(playback_preferences, dict) else {}
        self.on_home_callback = on_home
        self.on_player_callback = on_player
        self.on_adjustments_callback = on_adjustments
        self.closing = False
        self.navigating = False
        self.selection_controls = []
        self.expander_controls = []
        self.expander_by_key = {}
        self.check_groups = {
            "intro": {}, "main_a": {}, "main_b": {},
            "fill_a": {}, "fill_b": {}, "ending": {},
        }
        self.available = set(analysis.get("available_sections", []))

        panel = wx.Panel(self)
        outer = wx.BoxSizer(wx.VERTICAL)

        top = wx.BoxSizer(wx.HORIZONTAL)
        self.home_button = wx.Button(panel, label="Voltar para HOME")
        self.home_button.SetName("Voltar a tela inicial")
        self.home_button.Bind(wx.EVT_BUTTON, self.on_go_home)
        top.Add(self.home_button, 0, wx.RIGHT, 8)
        self.player_button = wx.Button(panel, label="Voltar ao reprodutor SFF2")
        self.player_button.SetName("Voltar ao reprodutor SFF2")
        self.player_button.Bind(wx.EVT_BUTTON, self.on_go_player)
        top.Add(self.player_button, 0, wx.RIGHT, 8)
        self.adjust_button = wx.Button(panel, label="Ajustar timbres e volumes")
        self.adjust_button.SetName("Abrir a tela de ajuste de timbres e volumes")
        self.adjust_button.Bind(wx.EVT_BUTTON, self.on_go_adjustments)
        top.Add(self.adjust_button, 0)
        outer.Add(top, 0, wx.EXPAND | wx.ALL, 8)

        title = wx.StaticText(panel, label="CONVERSOR SFF2 / SFF GE PARA PSR-E483")
        font = title.GetFont()
        font.SetWeight(wx.FONTWEIGHT_BOLD)
        font.SetPointSize(font.GetPointSize() + 2)
        title.SetFont(font)
        outer.Add(title, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        file_name = self.source_path.name if self.source_path else "Arquivo SFF2"
        self.file_label = wx.StaticText(panel, label=f"Arquivo recebido da HOME: {file_name}")
        self.file_label.SetName(f"Arquivo STY recebido da HOME: {file_name}")
        self.file_label.Wrap(1000)
        outer.Add(self.file_label, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)

        description = wx.StaticText(
            panel,
            label=(
                "Selecione uma origem para Main A e, opcionalmente, outra para Main B. "
                "Introducao, viradas e finalizacao sao opcionais. A conversao SFF2 para SFF1 perde recursos SFF GE."
            ),
        )
        description.Wrap(1000)
        outer.Add(description, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        self.details = wx.TextCtrl(
            panel,
            value=self._format_analysis(),
            style=wx.TE_MULTILINE | wx.TE_READONLY | wx.HSCROLL,
            size=(-1, 125),
        )
        self.details.SetName("Analise do SFF2, canais Ctb2, regras Guitar e avisos da conversao")
        outer.Add(self.details, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        compatibility_label = wx.StaticText(panel, label="TIMBRES INCOMPATIVEIS E SUBSTITUICOES SUGERIDAS:")
        outer.Add(compatibility_label, 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
        self.compatibility_details = wx.TextCtrl(
            panel, value=self._format_voice_compatibility(),
            style=wx.TE_MULTILINE | wx.TE_READONLY | wx.HSCROLL,
            size=(-1, 105),
        )
        self.compatibility_details.SetName("Lista de trilhas SFF2 com timbres incompatíveis e substituicoes previstas para o PSR-E483")
        outer.Add(self.compatibility_details, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        options_box = wx.StaticBoxSizer(wx.VERTICAL, panel, "OPCOES DE CONVERSAO")
        volume_row = wx.BoxSizer(wx.HORIZONTAL)
        volume_label = wx.StaticText(panel, label="Reducao geral de volume CC7 (%):")
        volume_row.Add(volume_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.reduction_spin = wx.SpinCtrl(
            panel, min=0, max=100, initial=DEFAULT_REDUCTION_PERCENT, size=(90, -1)
        )
        self.reduction_spin.SetName("Reducao geral CC7 entre zero e cem por cento; valor herdado do reprodutor")
        preferred_reduction = self.playback_preferences.get("reduction_percent", DEFAULT_REDUCTION_PERCENT)
        try:
            preferred_reduction = max(0, min(100, int(preferred_reduction)))
        except (TypeError, ValueError):
            preferred_reduction = DEFAULT_REDUCTION_PERCENT
        self.reduction_spin.SetValue(preferred_reduction)
        volume_row.Add(self.reduction_spin, 0, wx.ALIGN_CENTER_VERTICAL)
        options_box.Add(volume_row, 0, wx.ALL, 6)

        self.remap_check = wx.CheckBox(
            panel,
            label="Substituir somente timbres incompatíveis com o PSR-E483",
        )
        self.remap_check.SetName("Ativar correspondencia automatica individual de timbres incompatíveis")
        self.remap_check.SetValue(bool(self.playback_preferences.get("remap_voices", True)))
        options_box.Add(self.remap_check, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)

        self.flatten_guitar_check = wx.CheckBox(
            panel,
            label="Simplificar regras Guitar que nao existem em SFF1 (perde articulacoes GE)",
        )
        self.flatten_guitar_check.SetName(
            "Converter zonas NTR Guitar para Root Fixed e NTT Bypass; necessario para exportar em SFF1"
        )
        self.flatten_guitar_check.SetValue(True)
        options_box.Add(self.flatten_guitar_check, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)
        outer.Add(options_box, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        sections_label = wx.StaticText(panel, label="SECOES DE ORIGEM - EXPANDA O GRUPO E MARQUE UMA OPCAO:")
        outer.Add(sections_label, 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
        self.sections_panel = wx.ScrolledWindow(panel, style=wx.VSCROLL)
        self.sections_panel.SetName("Grupos expansivos para selecionar secoes de origem do arquivo SFF2")
        self.sections_panel.SetScrollRate(0, 18)
        self.sections_sizer = wx.BoxSizer(wx.VERTICAL)
        self.sections_panel.SetSizer(self.sections_sizer)
        outer.Add(self.sections_panel, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        self._build_expanders()

        selected_label = wx.StaticText(panel, label="DETALHAMENTO DA SELECAO:")
        outer.Add(selected_label, 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
        self.selection_details = wx.TextCtrl(
            panel,
            value="Selecione as secoes desejadas.",
            style=wx.TE_MULTILINE | wx.TE_READONLY | wx.HSCROLL,
            size=(-1, 90),
        )
        self.selection_details.SetName("Resumo das secoes de origem que serao convertidas para SFF1")
        outer.Add(self.selection_details, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        actions = wx.BoxSizer(wx.HORIZONTAL)
        self.convert_button = wx.Button(panel, label="Converter para STY compativel com PSR-E483")
        self.convert_button.SetName("Converter o arquivo SFF2 selecionado para formato SFF1 do PSR-E483")
        self.convert_button.Bind(wx.EVT_BUTTON, self.on_convert)
        actions.Add(self.convert_button, 0)
        outer.Add(actions, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        self.status = wx.StaticText(panel, label="Pronto para configurar a conversao.")
        self.status.SetName("Estado do conversor SFF2/SFF GE")
        self.status.Wrap(1000)
        outer.Add(self.status, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        panel.SetSizer(outer)
        self.CreateStatusBar()
        self.SetStatusText("Conversor SFF2/SFF GE pronto.")
        apply_dark_theme(self)
        self.Maximize(True)
        self._update_selection_summary()
        self._update_convert_availability()
        self.restore_native_selection_appearance()
        wx.CallAfter(self.restore_native_selection_appearance)
        self.Bind(wx.EVT_CLOSE, self.on_close)
        self.home_button.SetFocus()

    def _format_voice_compatibility(self):
        """Analisa as vozes iniciais por canal/parte e mostra as substituicoes."""
        try:
            part_names = {}
            for mapping in self.analysis.get("section_source_part_names", {}).values():
                for channel, part_name in mapping.items():
                    part_names.setdefault(int(channel), str(part_name))
            if not part_names:
                for record in self.analysis.get("channel_records", []):
                    if record.get("tag") == "Ctb2":
                        channel = record.get("source_channel_number")
                        if channel is not None:
                            part_names[int(channel)] = str(record.get("part_name") or record.get("destination_part_name") or f"Canal {channel}")
            inventory = extract_style_track_inventory(
                self.analysis.get("events", []), style_format="SFF2", part_names_by_channel=part_names
            )
            changed = [item for item in inventory if item.get("default_changed")]
            if not changed:
                return "Nenhum timbre incompatível identificado na analise inicial. Os timbres reconhecidos serao preservados."
            lines = [f"{len(changed)} trilha(s) com substituicao automatica prevista:"]
            for item in changed:
                lines.append(
                    f"{item['part_name']} (canal de origem {item['channel']}): {item['source_name']} "
                    f"[MSB {item['source_msb']}, LSB {item['source_lsb']}, PC {item['source_program']}] "
                    f"-> {item['default_name']} [MSB {item['default_msb']}, LSB {item['default_lsb']}, PC {item['default_program']}]"
                )
            return "\n".join(lines)
        except Exception as error:
            return f"Nao foi possivel montar a previa de compatibilidade: {error}"

    def _format_analysis(self):
        lines = [
            f"Formato: {self.analysis.get('style_format_label', 'SFF2 / SFF GE')}",
            f"Tamanho: {self.analysis.get('raw_size', 0):,} bytes",
            f"MIDI: formato {self.analysis.get('midi_format')} / {self.analysis.get('track_count')} faixa(s)",
            f"CASM: {self.analysis.get('cseg_count', 0)} CSEG, {self.analysis.get('ctb2_count', 0)} Ctb2, {self.analysis.get('ctab_count', 0)} Ctab",
            f"Secoes encontradas: {', '.join(self.analysis.get('available_sections', [])) or 'Nenhuma'}",
            f"Regras Guitar: {len(self.analysis.get('guitar_rules', []))}",
            f"Blocos de audio: {', '.join(self.analysis.get('audio_chunks', [])) or 'Nenhum'}",
        ]
        lines.extend("AVISO: " + item for item in self.analysis.get("warnings", []))
        return "\n".join(lines)

    def _default_for(self, candidates, available):
        return next((name for name in candidates if name in available), None)

    def _make_expander(self, key, title, names, target, default, optional=False, expanded=False):
        pane = wx.CollapsiblePane(self.sections_panel, label=title, style=wx.CP_DEFAULT_STYLE)
        pane.SetName(f"Grupo expansivel: {title}. Use Enter ou Espaco para expandir ou recolher.")
        pane.SetToolTip(f"Expande a lista de caixas de selecao para {title}.")
        pane.Bind(wx.EVT_COLLAPSIBLEPANE_CHANGED, self.on_expander_changed)
        self.expander_controls.append(pane)
        self.expander_by_key[key] = pane
        contents = pane.GetPane()
        contents.SetName(f"Opcoes de {title}")
        choices = wx.BoxSizer(wx.VERTICAL)
        for name in names:
            checkbox = wx.CheckBox(contents, id=wx.ID_ANY, label=name, style=wx.CHK_2STATE)
            checkbox.SetName(f"Caixa de selecao: {name} para {title}")
            checkbox.SetToolTip("Marque para escolher esta secao. Somente uma opcao pode ficar marcada neste grupo.")
            checkbox.SetValue(name == default)
            checkbox.Bind(
                wx.EVT_CHECKBOX,
                lambda event, group=key, section=name, is_optional=optional: self.on_choice(
                    event, group, section, is_optional
                ),
            )
            target[name] = checkbox
            self.selection_controls.append(checkbox)
            choices.Add(checkbox, 0, wx.ALL | wx.ALIGN_LEFT, 6)
        if not names:
            empty = wx.StaticText(contents, label="Nenhuma secao disponivel neste grupo.")
            empty.SetName(f"Nenhuma opcao para {title}")
            choices.Add(empty, 0, wx.ALL, 8)
        contents.SetSizer(choices)
        contents.Layout()
        self.sections_sizer.Add(pane, 0, wx.EXPAND | wx.ALL, 4)
        pane.Collapse(not expanded)

    def _build_expanders(self):
        intros = [name for name in INTRO_ORDER if name in self.available]
        mains = [name for name in MAIN_ORDER if name in self.available]
        fills = [name for name in FILL_ORDER if name in self.available]
        endings = [name for name in ENDING_ORDER if name in self.available]

        default_intro = self._default_for(["Intro B", "Intro A", "Intro C"], intros)
        default_main_a = self._default_for(["Main A", "Main B", "Main C", "Main D"], mains)
        remaining_mains = [name for name in mains if name != default_main_a]
        default_main_b = self._default_for(["Main B", "Main A", "Main C", "Main D"], remaining_mains)
        default_fill_a = self._default_for(["Fill In AA", "Fill In CC", "Fill In BB", "Fill In DD"], fills)
        remaining_fills = [name for name in fills if name != default_fill_a]
        default_fill_b = (
            self._default_for(["Fill In BB", "Fill In DD", "Fill In AA", "Fill In CC"], remaining_fills)
            if default_main_b else None
        )
        default_ending = self._default_for(["Ending B", "Ending A", "Ending C"], endings)

        self._make_expander("intro", "INTRODUCAO - opcional; escolha uma", intros, self.check_groups["intro"], default_intro, True, False)
        self._make_expander("main_a", "MAIN A DO E483 - escolha uma origem", mains, self.check_groups["main_a"], default_main_a, False, True)
        self._make_expander("fill_a", "VIRADA A - opcional", fills, self.check_groups["fill_a"], default_fill_a, True, False)
        self._make_expander("main_b", "MAIN B DO E483 - opcional; escolha outra origem", mains, self.check_groups["main_b"], default_main_b, True, False)
        self._make_expander("fill_b", "VIRADA B - opcional", fills, self.check_groups["fill_b"], default_fill_b, True, False)
        self._make_expander("ending", "FINALIZACAO - opcional; escolha uma", endings, self.check_groups["ending"], default_ending, True, False)
        self.sections_sizer.Layout()
        self.sections_panel.Layout()
        self.sections_panel.FitInside()

    def _selected(self, group):
        return next((name for name, check in self.check_groups[group].items() if check.GetValue()), None)

    def on_choice(self, event, group, selected_name, optional):
        clicked = self.check_groups[group][selected_name]
        if clicked.GetValue():
            for name, checkbox in self.check_groups[group].items():
                if name != selected_name:
                    checkbox.SetValue(False)
        elif not optional:
            clicked.SetValue(True)
        if group in ("main_a", "main_b"):
            other_group = "main_b" if group == "main_a" else "main_a"
            other = self._selected(other_group)
            if other == selected_name:
                for check in self.check_groups[other_group].values():
                    check.SetValue(False)
                self.status.SetLabel(
                    "A outra variacao foi desmarcada porque Main A e Main B precisam ser diferentes."
                )
        if group in ("fill_a", "fill_b"):
            other_group = "fill_b" if group == "fill_a" else "fill_a"
            if self._selected(other_group) == selected_name and clicked.GetValue():
                for check in self.check_groups[other_group].values():
                    check.SetValue(False)
                self.status.SetLabel(
                    "A outra virada foi desmarcada porque os slots A e B precisam ser diferentes."
                )
        self._update_selection_summary()
        self._update_convert_availability()
        event.Skip()

    def _current_selection(self):
        return {
            "intro": self._selected("intro"),
            "main_a": self._selected("main_a"),
            "fill_a": self._selected("fill_a"),
            "main_b": self._selected("main_b"),
            "fill_b": self._selected("fill_b"),
            "ending": self._selected("ending"),
        }

    def _update_selection_summary(self):
        selected = self._current_selection()
        lines = [
            f"Introducao: {selected['intro'] or 'nenhuma'}",
            f"Main A do E483: {selected['main_a'] or 'nao selecionada'}",
            f"Virada A: {selected['fill_a'] or 'nenhuma'}",
            f"Main B do E483: {selected['main_b'] or 'nenhuma'}",
            f"Virada B: {selected['fill_b'] or 'nenhuma'}",
            f"Finalizacao: {selected['ending'] or 'nenhuma'}",
        ]
        self.selection_details.SetValue("\n".join(lines))

    def _update_convert_availability(self):
        audio = self.analysis.get("audio_chunks", [])
        main_a = self._selected("main_a")
        main_b = self._selected("main_b")
        has_casm = list(self.analysis.get("chunks", [])).count("CASM") == 1
        has_channel_map = any(self.analysis.get("section_channel_maps", {}).values())
        valid = bool(main_a) and not audio and has_casm and has_channel_map
        if main_b == main_a and main_b:
            valid = False
        if self._selected("fill_b") and not main_b:
            valid = False
        if self._selected("fill_a") and self._selected("fill_a") == self._selected("fill_b"):
            valid = False
        if valid:
            try:
                selection = self._current_selection()
                source_order, _rename, _target = _build_section_selection(
                    self.available,
                    selection["intro"], selection["main_a"], selection["fill_a"],
                    selection["main_b"], selection["fill_b"], selection["ending"],
                )
                _source_to_destination_map(self.analysis, source_order)
            except Exception:
                valid = False
        self.convert_button.Enable(valid)
        if audio:
            self.status.SetLabel(
                "Conversao bloqueada: este arquivo contem blocos de audio/amostras que seriam perdidos."
            )
        elif not has_casm or not has_channel_map:
            self.status.SetLabel(
                "Conversao indisponivel: nao foi possivel validar um CASM unico e mapeamentos de canais Ctb2/Ctab."
            )
        elif not main_a:
            self.status.SetLabel("Selecione uma origem para Main A antes de converter.")
        elif not valid:
            self.status.SetLabel(
                "Revise as escolhas: Main A/Main B e viradas precisam ser distintas e ter mapeamentos consistentes."
            )
        else:
            self.status.SetLabel(
                "Configuracao pronta. A conversao para SFF1 sera experimental e podera perder regras SFF GE."
            )

    def on_expander_changed(self, event):
        self.sections_sizer.Layout()
        self.sections_panel.Layout()
        self.sections_panel.FitInside()
        event.Skip()

    def restore_native_selection_appearance(self):
        if self.closing:
            return
        for control in self.selection_controls + self.expander_controls:
            try:
                control.SetBackgroundColour(wx.NullColour)
                control.SetForegroundColour(wx.NullColour)
                control.Refresh()
            except (AttributeError, RuntimeError):
                pass

    def on_convert(self, event):
        selected = self._current_selection()
        try:
            source_order, _renames, target_order = _build_section_selection(
                self.available,
                selected["intro"], selected["main_a"], selected["fill_a"],
                selected["main_b"], selected["fill_b"], selected["ending"],
            )
            output_dir = self.source_path.parent / OUTPUT_FOLDER_NAME
            default_filename = f"{self.source_path.stem}_SFF2_para_E483.sty"
            confirmation = (
                f"Arquivo de origem: {self.source_path.name}\n"
                f"Secoes de origem: {', '.join(source_order)}\n"
                f"Secoes de destino: {', '.join(target_order)}\n"
                f"Reducao CC7: {self.reduction_spin.GetValue()}%\n\n"
                "A conversao utiliza a zona media das regras Ctb2, descarta zonas baixa/alta "
                "e simplifica recursos Guitar se necessario.\n\n"
                + self._format_voice_compatibility()
                + "\n\nConfira as informacoes, escolha o nome do arquivo e confirme."
            )
            dialog = converte.ConversionConfirmDialog(
                self, "Confirmar conversao SFF2/SFF GE", confirmation,
                default_filename, output_dir
            )
            try:
                if dialog.ShowModal() != wx.ID_OK:
                    return
                output_name = dialog.get_filename()
            finally:
                dialog.Destroy()
            destination_path = output_dir / output_name
            result = convert_sff2_file(
                self.source_path,
                selected_intro=selected["intro"],
                selected_main_a=selected["main_a"],
                selected_fill_a=selected["fill_a"],
                selected_main_b=selected["main_b"],
                selected_fill_b=selected["fill_b"],
                selected_ending=selected["ending"],
                reduction_percent=self.reduction_spin.GetValue(),
                remap_unknown_voices=self.remap_check.GetValue(),
                flatten_guitar=self.flatten_guitar_check.GetValue(),
                track_adjustments=self.track_adjustments,
                destination_path=destination_path,
            )
            report = [
                "CONVERSAO SFF2 / SFF GE PARA PSR-E483 CONCLUIDA",
                f"Arquivo gerado: {result['destination']}",
                f"Tamanho: {result['size']:,} bytes",
                f"Secoes de origem: {', '.join(result['source_sections'])}",
                f"Secoes de destino: {', '.join(result['target_sections'])}",
                f"Reducao CC7: {result['volume_reduction_percent']}%",
                f"Timbres substituidos automaticamente: {len(result['remapped_voices'])}",
            ]
            if result["remapped_voices"]:
                report.append("TRILHAS COM TIMBRES SUBSTITUIDOS POR INCOMPATIBILIDADE:")
                for item in result["remapped_voices"]:
                    report.append(
                        f"{item.get('part_name', 'Parte nao identificada')} - Canal de origem {item['channel']}: "
                        f"{item.get('source_name', 'Timbre original')} "
                        f"(MSB {item['source_msb']}, LSB {item['source_lsb']}, PC {item['program']}) "
                        f"-> {item.get('target_name', 'Timbre substituto')} "
                        f"(MSB {item['target_msb']}, LSB {item['target_lsb']}, PC {item['target_program']}). "
                        f"Motivo: {item.get('method', 'incompatibilidade de banco/timbre')}"
                    )
            else:
                report.append("Nenhum timbre foi substituido automaticamente por incompatibilidade.")
            report.append("Mapeamento de canais de origem para destino:")
            for source_channel, destinations in sorted(result["source_to_destination_channels"].items()):
                report.append(
                    f"  Canal de origem {source_channel}: destino(s) "
                    + ", ".join(str(value) for value in destinations)
                )
            report.extend("AVISO: " + item for item in result["warnings"])
            report_path = result["destination"].with_name(result["destination"].stem + "_relatorio.txt")
            report_path.write_text("\n".join(report) + "\n", encoding="utf-8")
            report.append(f"Relatorio salvo em: {report_path}")
            self.details.SetValue("\n".join(report))
            if result["remapped_voices"]:
                compatibility_lines = ["SUBSTITUICOES REALIZADAS NESTA CONVERSAO:"]
                for item in result["remapped_voices"]:
                    compatibility_lines.append(
                        f"{item.get('part_name', 'Parte nao identificada')} - Canal de origem {item['channel']}: "
                        f"{item.get('source_name', 'Timbre original')} -> "
                        f"{item.get('target_name', 'Timbre substituto')} ({item.get('method', 'incompatibilidade')})"
                    )
                self.compatibility_details.SetValue("\n".join(compatibility_lines))
            else:
                self.compatibility_details.SetValue(
                    "Nesta conversao, nenhum timbre precisou ser substituido automaticamente."
                )
            self.status.SetLabel("Conversao concluida. O arquivo original foi preservado.")
            wx.MessageBox(
                "Arquivo convertido com sucesso.\n\n"
                f"Arquivo: {result['destination']}\n"
                f"Relatorio: {report_path}",
                "Conversao concluida", wx.OK | wx.ICON_INFORMATION, self
            )
        except Exception as error:
            self.status.SetLabel(f"Falha na conversao: {error}")
            wx.MessageBox(str(error), "Nao foi possivel converter este SFF2", wx.OK | wx.ICON_WARNING, self)

    def _navigate(self, callback, label):
        if self.navigating:
            return
        if not callable(callback):
            wx.MessageBox(f"A navegacao para {label} nao esta disponivel.", "Navegacao indisponivel", wx.OK | wx.ICON_INFORMATION, self)
            return
        self.navigating = True
        self.Hide()
        self.Destroy()
        callback()

    def on_go_home(self, event):
        self._navigate(self.on_home_callback, "HOME")

    def on_go_player(self, event):
        self._navigate(self.on_player_callback, "reprodutor")

    def on_go_adjustments(self, event):
        self._navigate(self.on_adjustments_callback, "ajuste de timbres e volumes")

    def on_close(self, event):
        self.closing = True
        event.Skip()
