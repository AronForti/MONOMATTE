"""SAM 3 sul frame di riferimento (risoluzione proxy): rilevamento persone da testo e correzione con click."""
from __future__ import annotations

import copy
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import cv2
import numpy as np
import torch
from PIL import Image

from .config import CFG
from .models import resolve_model_path


@dataclass
class Instance:
    mask: np.ndarray            # bool (h, w), eventualmente rifinita coi click
    box: np.ndarray             # xyxy in pixel proxy
    score: float
    selected: bool = True
    points: list = field(default_factory=list)   # [(x, y, label)] label 1 = aggiungi, 0 = togli
    manual: bool = False        # True = zona aggiunta a mano col click (non trovata dal prompt)
    cut: Optional[np.ndarray] = None   # pixel tolti a mano: la chiusura delle fessure non li riempie
    base_mask: Optional[np.ndarray] = None   # maschera iniziale prima dei click (per delete_point deterministico)
    base_box: Optional[np.ndarray] = None
    obj_id: int = 0                          # ID stabile dell'oggetto lungo tutta la clip (1, 2, ...; 0 = da assegnare)
    authored: bool = True                    # True = rilevato/modificato su questo frame; False = propagato live

    def __post_init__(self):
        if self.base_mask is None:
            self.base_mask = self.mask.copy()
        if self.base_box is None:
            self.base_box = np.array(self.box, dtype=np.float32, copy=True)


class Segmenter:
    """Un solo modello SAM 3 condiviso; si sposta in RAM durante lo scontorno per liberare VRAM."""

    def __init__(self):
        self.model = None
        self.proc = None
        self.state = None
        self.key = None
        self.on_gpu = False
        self.lock = threading.RLock()

    def _ensure(self):
        if self.model is None:
            ckpt = resolve_model_path("sam3")
            if ckpt is None:
                raise FileNotFoundError(
                    "Modello SAM 3 non scaricato: clicca sull'icona Impostazioni (⚙) in alto a destra e premi DOWNLOAD su SAM 3."
                )
            from sam3.model_builder import build_sam3_image_model
            from sam3.model.sam3_image_processor import Sam3Processor
            self.model = build_sam3_image_model(checkpoint_path=str(ckpt), load_from_HF=False,
                                                enable_inst_interactivity=True, device="cuda")
            # Sam3TrackerPredictor.__init__ entra in un torch.autocast(bfloat16) globale: lo chiudiamo
            # subito e lo attiviamo solo nei blocchi `with` locali, per non influenzare MatAnyone.
            trk = getattr(getattr(self.model, "inst_interactive_predictor", None), "model", None)
            ctx = getattr(trk, "bf16_context", None)
            if ctx is not None:
                try:
                    ctx.__exit__(None, None, None)
                except Exception:  # noqa: BLE001
                    pass
                trk.bf16_context = None
            self.proc = Sam3Processor(self.model, confidence_threshold=0.5)
            self.on_gpu = True
        elif not self.on_gpu:
            self.model.to("cuda")
            self.on_gpu = True

    def ensure_gpu(self):
        with self.lock:
            self._ensure()
            return self.model

    def offload(self):
        with self.lock:
            if self.model is not None and self.on_gpu:
                self.model.to("cpu")
                self.on_gpu = False
            self.state, self.key = None, None
            torch.cuda.empty_cache()

    def _set_image(self, key, rgb: np.ndarray):
        self._ensure()
        if self.key != key or self.state is None:
            with torch.inference_mode(), torch.autocast("cuda", dtype=torch.bfloat16):
                self.state = self.proc.set_image(Image.fromarray(np.ascontiguousarray(rgb)))
            self.key = key

    def detect(self, key, rgb: np.ndarray, prompt: str, threshold: float = 0.5) -> list[Instance]:
        with self.lock:
            self._set_image(key, rgb)
            self.proc.reset_all_prompts(self.state)
            self.proc.set_confidence_threshold(float(threshold))
            with torch.inference_mode(), torch.autocast("cuda", dtype=torch.bfloat16):
                out = self.proc.set_text_prompt(prompt=prompt.strip() or "person", state=self.state)
            masks = out["masks"].squeeze(1).cpu().numpy().astype(bool)
            boxes = out["boxes"].float().cpu().numpy()
            scores = out["scores"].float().cpu().numpy()
        inst = [Instance(m, b, float(s)) for m, b, s in zip(masks, boxes, scores) if m.any()]
        inst.sort(key=lambda i: float(i.box[0]))   # numerazione da sinistra a destra
        return inst

    def predict(self, key, rgb: np.ndarray, points: list, box: Optional[np.ndarray] = None) -> np.ndarray:
        with self.lock:
            self._set_image(key, rgb)
            pc = np.array([[p[0], p[1]] for p in points], np.float32) if points else None
            pl = np.array([p[2] for p in points], np.int32) if points else None
            multi = box is None and len(points) == 1
            with torch.inference_mode(), torch.autocast("cuda", dtype=torch.bfloat16):
                m, s, _ = self.model.predict_inst(self.state, point_coords=pc, point_labels=pl,
                                                  box=None if box is None else np.asarray(box, np.float32),
                                                  multimask_output=multi)
        i = int(np.argmax(s)) if multi else 0
        return np.asarray(m[i]) > 0


def _clip_box(box, w, h, grow=0.0):
    x0, y0, x1, y1 = [float(v) for v in box]
    gx, gy = (x1 - x0) * grow, (y1 - y0) * grow
    return np.array([max(0, x0 - gx), max(0, y0 - gy), min(w - 1, x1 + gx), min(h - 1, y1 + gy)], np.float32)


def _inside(box, x, y) -> bool:
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def _bbox(mask: np.ndarray) -> np.ndarray:
    ys, xs = np.nonzero(mask)
    return np.array([xs.min(), ys.min(), xs.max(), ys.max()], np.float32)


def _drop_near(points: list, x: int, y: int, label: int, r: float) -> list:
    """Toglie i punti di segno `label` vicini a (x, y): un + sopra un − (o viceversa) sostituisce il vecchio."""
    return [p for p in points if not (p[2] == label and (p[0] - x) ** 2 + (p[1] - y) ** 2 <= r * r)]


def _union_box(a, b) -> np.ndarray:
    return np.array([min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])], np.float32)


def _component_near(m8: np.ndarray, x: int, y: int, radius: int) -> Optional[np.ndarray]:
    """Componente connessa di m8 sotto (x, y), altrimenti la più vicina entro `radius` pixel."""
    if not m8.any():
        return None
    _, lab = cv2.connectedComponents(m8, connectivity=8)
    lbl = int(lab[y, x])
    if lbl == 0:
        h, w = m8.shape
        x0, x1, y0, y1 = max(0, x - radius), min(w, x + radius + 1), max(0, y - radius), min(h, y + radius + 1)
        win = lab[y0:y1, x0:x1]
        ys, xs = np.nonzero(win)
        if len(ys) == 0:
            return None
        d2 = (ys + y0 - y) ** 2 + (xs + x0 - x) ** 2
        i = int(np.argmin(d2))
        if d2[i] > radius * radius:
            return None
        lbl = int(win[ys[i], xs[i]])
    return lab == lbl


def suggested_gap(width: int, height: int) -> int:
    """Valore indicativo quando si accende la chiusura, in pixel a piena risoluzione (~2% del lato corto: 22 px in
    1080p). Spenta di default: nella clip verticale di prova la fessura di 8-18 px era sfondo vero tra braccio e busto."""
    return int(round(0.02 * min(width, height)))


def gap_to_proxy(gap_px: int, full_hw: tuple[int, int], proxy_hw: tuple[int, int]) -> int:
    """Pixel a piena risoluzione -> pixel della maschera proxy (dove avviene la chiusura)."""
    return int(round(max(0, int(gap_px)) * min(proxy_hw) / max(1, min(full_hw))))


def close_gaps(mask: np.ndarray, k: int, keep_out: Optional[np.ndarray] = None) -> np.ndarray:
    """Chiude le fessure più strette di circa k pixel (cordini, pieghe scure che SAM lascia fuori) con una
    chiusura morfologica a disco. Le aperture più larghe restano aperte.
    Il quadro è esteso per replica: una fessura che esce dal bordo si chiude fino al bordo, mentre una
    striscia di sfondo tra persona e bordo non viene riempita. keep_out: pixel tolti a mano, mai richiusi."""
    k = int(k)
    if k < 2 or not mask.any():
        return mask
    k += 1 - k % 2
    ker = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    m8 = cv2.copyMakeBorder(mask.astype(np.uint8), k, k, k, k, cv2.BORDER_REPLICATE)
    closed = cv2.morphologyEx(m8, cv2.MORPH_CLOSE, ker)[k:-k, k:-k].astype(bool)
    if keep_out is not None:
        closed &= ~keep_out
    return closed | mask


def refine_mask_shape(
    mask: np.ndarray,
    gap: int = 0,
    erode: int = 0,
    dilate: int = 0,
    smooth: int = 0,
    keep_out: Optional[np.ndarray] = None,
) -> np.ndarray:
    """Applica in ordine: chiusura fessure -> erode -> dilate -> smooth (bordo binario arrotondato).
    Tutte le misure sono in pixel proxy (0 = spento). Il padding per replica evita artefatti ai bordi."""
    m = np.asarray(mask, dtype=bool)
    if not m.any():
        return m
    gap_i = max(0, int(gap))
    er_i = max(0, int(erode))
    di_i = max(0, int(dilate))
    sm_i = max(0, int(smooth))
    if gap_i >= 2:
        m = close_gaps(m, gap_i, keep_out=keep_out)
    if er_i >= 1 and m.any():
        k = 2 * er_i + 1
        ker = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
        m8 = cv2.copyMakeBorder(m.astype(np.uint8), er_i, er_i, er_i, er_i, cv2.BORDER_REPLICATE)
        m = cv2.erode(m8, ker)[er_i:-er_i, er_i:-er_i].astype(bool)
    if di_i >= 1 and m.any():
        k = 2 * di_i + 1
        ker = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
        m8 = cv2.copyMakeBorder(m.astype(np.uint8), di_i, di_i, di_i, di_i, cv2.BORDER_REPLICATE)
        m = cv2.dilate(m8, ker)[di_i:-di_i, di_i:-di_i].astype(bool)
    if sm_i >= 1 and m.any():
        sigma = float(sm_i)
        pad = max(1, int(np.ceil(sigma * 3.0)))
        mf = cv2.copyMakeBorder(m.astype(np.float32), pad, pad, pad, pad, cv2.BORDER_REPLICATE)
        blurred = cv2.GaussianBlur(mf, (0, 0), sigmaX=sigma, sigmaY=sigma, borderType=cv2.BORDER_REPLICATE)
        m = blurred[pad:-pad, pad:-pad] >= 0.5
    return m


def local_change(diff: np.ndarray, x: int, y: int, radius: int, k: int) -> Optional[np.ndarray]:
    """La parte di `diff` (pixel che SAM cambierebbe) che riguarda il click.

    Due previsioni SAM differiscono sempre di qualche pixel lungo tutto il contorno: un'apertura
    morfologica stacca quegli scarti sottili, si prende la zona sotto il click e se ne recupera il bordo
    esatto solo nei dintorni. Così un click cambia la zona cliccata e lascia invariato il resto.
    Se SAM non cambia proprio il punto cliccato non si tocca nulla (None).
    Zone più sottili del kernel (cavi, ciocche): ripiego sulla componente grezza sotto il click."""
    if diff is None or not diff[y, x]:
        return None
    d8 = diff.astype(np.uint8)
    ker = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    core = _component_near(cv2.morphologyEx(d8, cv2.MORPH_OPEN, ker), x, y, radius)
    if core is not None:
        comp = cv2.dilate(core.astype(np.uint8), ker, iterations=2).astype(bool) & diff
        if comp[y, x]:
            return comp
    return _component_near(d8, x, y, 0)


def separate_tracks(current: dict[int, np.ndarray], previous: dict[int, np.ndarray]) -> dict[int, np.ndarray]:
    """Se due tracce collassano, stima il moto comune dagli altri oggetti rimasti distinti."""
    ids = list(current.keys() & previous.keys())
    if len(ids) < 3:
        return current
    areas = {oid: np.count_nonzero(current[oid]) for oid in ids}
    collisions = set()
    for k, oid in enumerate(ids):
        for other in ids[:k]:
            overlap = np.count_nonzero(current[oid] & current[other])
            if overlap > 0.6 * min(areas[oid], areas[other]):
                collisions.update((oid, other))
    anchors = set(ids) - collisions
    if not collisions or not anchors:
        return current

    def center(mask):
        x, y, w, h = cv2.boundingRect(mask.view(np.uint8))
        return np.array([x + w / 2, y + h / 2])

    offsets = [center(current[i]) - center(previous[i]) for i in anchors]
    dx, dy = np.median(offsets, axis=0)
    result = current.copy()
    for oid in collisions:
        old = previous[oid]
        result[oid] = cv2.warpAffine(old.view(np.uint8), np.float32([[1, 0, dx], [0, 1, dy]]),
                                     old.shape[::-1], flags=cv2.INTER_NEAREST).astype(bool)
    return result


def match_detections(references: dict[int, np.ndarray], candidates: list[Instance]) -> dict[int, Instance]:
    """Assegnazione globale uno a uno. A parità di sovrapposizione favorisce posizione e scala simili."""
    from scipy.optimize import linear_sum_assignment

    if not references or not candidates:
        return {}
    ids = list(references)
    scores = np.empty((len(ids), len(candidates)))
    areas = [np.count_nonzero(c.mask) for c in candidates]
    for row, oid in enumerate(ids):
        mask = references[oid]
        area = np.count_nonzero(mask)
        x, y, w, h = cv2.boundingRect(mask.view(np.uint8))
        for col, candidate in enumerate(candidates):
            x0, y0, x1, y1 = candidate.box
            intersection = np.count_nonzero(mask & candidate.mask)
            iou = intersection / max(1, area + areas[col] - intersection)
            distance = np.hypot((x0 + x1 - 2*x - w) / max(1, 2*w),
                                (y0 + y1 - 2*y - h) / max(1, 2*h))
            scale = min(area, areas[col]) / max(1, area, areas[col])
            scores[row, col] = 4 * iou + 1 / (1 + distance) + 0.5 * scale + 0.1 * candidate.score
    rows, cols = linear_sum_assignment(scores, maximize=True)
    return {ids[r]: candidates[c] for r, c in zip(rows, cols)}


class MaskEditor:
    """Persone rilevate + zone aggiunte a mano. I click cambiano solo la zona cliccata;
    maschera finale = unione delle istanze selezionate, ognuna rifinita (chiudi fessure -> erode -> dilate -> smooth)."""

    MODES = ("toggle", "add", "remove")

    def __init__(self, shape: tuple[int, int], gap: int = 0, next_obj_id: int = 1,
                 erode: int = 0, dilate: int = 0, smooth: int = 0):
        self.h, self.w = shape
        self.gap = int(gap)                                # fessure da chiudere, in pixel proxy (0 = spento)
        self.erode = int(erode)                            # erosione per istanza, in pixel proxy (0 = spento)
        self.dilate = int(dilate)                          # dilatazione per istanza, in pixel proxy (0 = spento)
        self.smooth = int(smooth)                          # smussatura binaria (blur + soglia 0.5), px proxy (0 = spento)
        self.instances: list[Instance] = []
        self._history: list = []
        self.next_obj_id = max(1, int(next_obj_id))
        side = max(self.h, self.w)
        self.radius = max(8, round(0.03 * side))          # tolleranza del click (~38 px a 1280)
        k = max(3, round(side / 320))
        self.k = k + 1 - k % 2                             # kernel dispari (5 px a 1280)

    def _alloc_obj_id(self) -> int:
        oid = int(self.next_obj_id)
        self.next_obj_id = oid + 1
        return oid

    def ensure_obj_ids(self, min_next_id: int = 1):
        """Garantisce che ogni istanza abbia un obj_id > 0 unico e aggiorna il contatore."""
        used: set[int] = set()
        nxt = max(int(self.next_obj_id), int(min_next_id), 1)
        for inst in self.instances:
            oid = int(getattr(inst, "obj_id", 0) or 0)
            if oid > 0 and oid not in used:
                used.add(oid)
                if oid >= nxt:
                    nxt = oid + 1
            else:
                inst.obj_id = 0
        for inst in self.instances:
            if not getattr(inst, "obj_id", 0):
                while nxt in used:
                    nxt += 1
                inst.obj_id = nxt
                used.add(nxt)
                nxt += 1
        self.next_obj_id = nxt

    def set_min_next_obj_id(self, min_next_id: int):
        if int(min_next_id) > self.next_obj_id:
            self.next_obj_id = int(min_next_id)

    # --- storia per "Annulla" ---
    def _push(self):
        self._history.append(copy.deepcopy(self.instances))
        self._history = self._history[-30:]

    def undo(self) -> bool:
        if not self._history:
            return False
        self.instances = self._history.pop()
        self.ensure_obj_ids(self.next_obj_id)
        return True

    def set_instances(self, inst: list[Instance]):
        self.instances, self._history = inst, []
        self.ensure_obj_ids(self.next_obj_id)

    def union_mask(self) -> np.ndarray:
        """Unione delle istanze selezionate, senza chiusura delle fessure."""
        m = np.zeros((self.h, self.w), bool)
        for i in self.instances:
            if i.selected:
                m |= i.mask
        return m

    def closed_union_mask(self) -> np.ndarray:
        """Unione delle istanze selezionate con sola chiusura fessure (per l'anteprima ciano nella vista Mask)."""
        if self.gap < 2:
            return self.union_mask()
        m = np.zeros((self.h, self.w), bool)
        for i in self.instances:
            if i.selected:
                m |= close_gaps(i.mask, self.gap, keep_out=i.cut)
        return m

    def _has_shape_mods(self) -> bool:
        return self.gap >= 2 or self.erode >= 1 or self.dilate >= 1 or self.smooth >= 1

    def final_mask(self) -> np.ndarray:
        """Maschera da usare: chiudi fessure -> erode -> dilate -> smooth per singola persona,
        così due attori vicini non vengono uniti."""
        if not self._has_shape_mods():
            return self.union_mask()
        m = np.zeros((self.h, self.w), bool)
        for i in self.instances:
            if i.selected:
                m |= self.instance_mask(i)
        return m

    def instance_mask(self, inst: Instance) -> np.ndarray:
        """Maschera bool finale di una singola istanza (chiudi fessure -> erode -> dilate -> smooth)."""
        if not self._has_shape_mods():
            return inst.mask
        return refine_mask_shape(
            inst.mask,
            gap=self.gap,
            erode=self.erode,
            dilate=self.dilate,
            smooth=self.smooth,
            keep_out=inst.cut,
        )

    def name(self, inst: Instance) -> str:
        n = int(getattr(inst, "obj_id", 0) or 0) or (self.instances.index(inst) + 1)
        return f"zona {n}" if inst.manual else f"persona {n}"

    def _hit(self, x, y, only_selected=None):
        hits = [i for i in self.instances if i.mask[y, x] and (only_selected is None or i.selected == only_selected)]
        return min(hits, key=lambda i: int(i.mask.sum())) if hits else None

    def _predict(self, seg: Segmenter, key, rgb, inst: Instance) -> np.ndarray:
        x0, y0, x1, y1 = inst.box
        for (px, py, lab) in inst.points:      # il box deve contenere i punti da aggiungere
            if lab == 1:
                x0, y0, x1, y1 = min(x0, px), min(y0, py), max(x1, px), max(y1, py)
        box = _clip_box((x0, y0, x1, y1), self.w, self.h, grow=0.02)
        return seg.predict(key, rgb, inst.points, box=box)

    def click(self, seg: Segmenter, key, rgb, x: int, y: int, mode: str, target_id: int = 0) -> str:
        x = int(np.clip(x, 0, self.w - 1))
        y = int(np.clip(y, 0, self.h - 1))
        if mode == "toggle":
            inst = self._hit(x, y)
            if inst is None:
                return "Nessuna persona o zona in quel punto."
            self._push()
            inst.selected = not inst.selected
            inst.authored = True
            return f"{self.name(inst).capitalize()} {'inclusa' if inst.selected else 'esclusa'}."
        target = next((i for i in self.instances if i.obj_id == target_id and i.selected), None) if target_id else None
        if target_id and target is None:
            return "Oggetto assente in questo fotogramma."
        if mode == "add":
            return self._add(seg, key, rgb, x, y, target)
        if mode == "remove":
            return self._remove(seg, key, rgb, x, y, target)
        return f"Modalità sconosciuta: {mode}"

    def _add(self, seg: Segmenter, key, rgb, x: int, y: int, target=None) -> str:
        included = target.mask[y, x] if target is not None else self._hit(x, y, True) is not None
        if included:
            return "Quel punto è già incluso nella maschera."
        self._push()
        near = [target] if target is not None else [
            i for i in self.instances if i.selected and _inside(_clip_box(i.box, self.w, self.h, 0.10), x, y)]
        for inst in sorted(near, key=lambda i: int(i.mask.sum())):
            old_pts = inst.points
            inst.points = _drop_near(old_pts, x, y, 0, self.radius / 3) + [(x, y, 1)]
            comp = local_change(self._predict(seg, key, rgb, inst) & ~inst.mask, x, y, self.radius, self.k)
            if comp is not None:
                inst.mask = inst.mask | comp
                if inst.cut is not None:
                    inst.cut = inst.cut & ~comp
                inst.box = _union_box(inst.box, _bbox(comp))
                inst.authored = True
                return f"Zona aggiunta alla {self.name(inst)} ({int(comp.sum())} px)."
            inst.points = old_pts
        if target is not None:
            self.undo()
            return "SAM non ha esteso l'oggetto selezionato."
        # nessuna persona vicina si estende fin lì: zona a parte, segmentata dal solo click
        m = seg.predict(key, rgb, [(x, y, 1)])
        if not m[y, x]:
            self.undo()
            return "SAM non ha trovato niente da aggiungere in quel punto."
        if m.mean() > 0.5:      # quasi certamente lo sfondo: meglio non riempire mezzo frame
            self.undo()
            return (f"Quel punto sembra sfondo (SAM prenderebbe il {m.mean():.0%} dell'immagine): non aggiunto. "
                    "Per recuperare un pezzo della persona clicca proprio sopra la parte mancante.")
        oid = self._alloc_obj_id()
        new_inst = Instance(m, _bbox(m), 1.0, True, [(x, y, 1)], manual=True, obj_id=oid, authored=True)
        self.instances.append(new_inst)
        return (f"Aggiunta la zona {oid} ({int(m.sum())} px). "
                "Se ha preso troppo: Annulla, oppure «Togli zona» sulla parte in più.")

    def _remove(self, seg: Segmenter, key, rgb, x: int, y: int, locked=None) -> str:
        target = locked or self._hit(x, y, True)
        if target is None or not target.mask[y, x]:
            return "Niente da togliere in quel punto."
        self._push()
        target.points = _drop_near(target.points, x, y, 1, self.radius / 3) + [(x, y, 0)]
        comp = local_change(target.mask & ~self._predict(seg, key, rgb, target), x, y, self.radius, self.k)
        if comp is None:
            self.undo()
            return ("SAM non ha separato una zona da togliere lì: prova un punto più all'interno della zona, "
                    "oppure escludi l'intera persona con «Includi / escludi».")
        for inst in ([locked] if locked is not None else list(self.instances)):
            if inst.selected:
                before = inst.mask
                after = before & ~comp
                if inst is target or not np.array_equal(before, after):
                    inst.mask = after
                    inst.cut = comp.copy() if inst.cut is None else (inst.cut | comp)   # e la chiusura non la riempie
                    inst.authored = True
                    if not inst.mask.any():
                        if inst.manual:
                            self.instances = [i for i in self.instances if i is not inst]
                        else:
                            inst.selected = False
        name = self.name(target) if any(i is target for i in self.instances) else "maschera"
        return f"Zona tolta dalla {name} ({int(comp.sum())} px)."

    def _replay_instance(self, seg: Segmenter, key, rgb, inst: Instance) -> bool:
        """Ricostruisce la maschera di un'istanza rigiocando i suoi punti superstiti dopo l'eliminazione di un pin."""
        pts = list(inst.points)
        if inst.manual:
            first_pos = next((i for i, p in enumerate(pts) if p[2] == 1), None)
            if first_pos is None:
                return False
            seed = pts.pop(first_pos)
            m = seg.predict(key, rgb, [seed])
            if not m.any():
                return False
            inst.mask = m
            inst.box = _bbox(m)
            inst.base_mask = m.copy()
            inst.base_box = inst.box.copy()
            inst.cut = None
            inst.points = [seed]
        else:
            inst.mask = inst.base_mask.copy()
            inst.box = np.array(inst.base_box, dtype=np.float32, copy=True)
            inst.cut = None
            inst.points = []
        for (px, py, lab) in pts:
            px = int(np.clip(int(px), 0, self.w - 1))
            py = int(np.clip(int(py), 0, self.h - 1))
            if lab == 1:
                inst.points = _drop_near(inst.points, px, py, 0, self.radius / 3) + [(px, py, 1)]
                comp = local_change(self._predict(seg, key, rgb, inst) & ~inst.mask, px, py, self.radius, self.k)
                if comp is not None:
                    inst.mask = inst.mask | comp
                    if inst.cut is not None:
                        inst.cut = inst.cut & ~comp
                    inst.box = _union_box(inst.box, _bbox(comp))
            else:
                inst.points = _drop_near(inst.points, px, py, 1, self.radius / 3) + [(px, py, 0)]
                comp = local_change(inst.mask & ~self._predict(seg, key, rgb, inst), px, py, self.radius, self.k)
                if comp is not None:
                    inst.mask = inst.mask & ~comp
                    inst.cut = comp.copy() if inst.cut is None else (inst.cut | comp)
        return bool(inst.mask.any())

    def delete_point(self, seg: Segmenter, key, rgb, inst_idx: int, pt_idx: int, target_id: int = 0) -> str:
        """Elimina un singolo punto +/− esistente e ricalcola la maschera in modo pulito."""
        if not (0 <= inst_idx < len(self.instances)):
            return "Nessun punto da eliminare."
        inst = self.instances[inst_idx]
        if target_id and inst.obj_id != target_id:
            return "Punto di un altro oggetto."
        if not (0 <= pt_idx < len(inst.points)):
            return "Nessun punto da eliminare."
        self._push()
        removed = inst.points.pop(pt_idx)
        inst.authored = True
        keep = self._replay_instance(seg, key, rgb, inst)
        if not keep:
            self.instances.pop(inst_idx)
        if removed[2] == 0 and not target_id:
            for other in list(self.instances):
                if other is not inst and other.cut is not None:
                    other.authored = True
                    if not self._replay_instance(seg, key, rgb, other):
                        self.instances.remove(other)
        sign = "+" if removed[2] == 1 else "−"
        return f"Punto {sign} eliminato."

    def toggle_instance(self, inst_idx: int) -> str:
        """Attiva o disattiva un'intera istanza rilevata (click sul pallino numerato)."""
        if not (0 <= inst_idx < len(self.instances)):
            return "Istanza non trovata."
        self._push()
        inst = self.instances[inst_idx]
        inst.selected = not inst.selected
        inst.authored = True
        return f"{self.name(inst).capitalize()} {'inclusa' if inst.selected else 'esclusa'}."

    def clear_all(self) -> str:
        """Svuota completamente tutte le istanze e i punti del frame corrente (annullabile con Annulla)."""
        if not self.instances:
            return "Maschera già vuota."
        self._push()
        self.instances = []
        return "Maschera cancellata."


PALETTE = [(255, 99, 71), (65, 140, 255), (60, 210, 90), (255, 200, 0), (230, 120, 230),
           (0, 206, 209), (255, 140, 0), (160, 120, 255)]
GAP_COLOR = (0, 240, 255)      # ciano pieno: fessure chiuse in automatico


def obj_color_rgb(obj_id: int) -> tuple[int, int, int]:
    idx = (int(obj_id) - 1) if int(obj_id) > 0 else 0
    return PALETTE[idx % len(PALETTE)]


def obj_color_hex(obj_id: int) -> str:
    r, g, b = obj_color_rgb(obj_id)
    return "#{:02x}{:02x}{:02x}".format(int(r), int(g), int(b))


def extract_overlay_vectors(editor: Optional[MaskEditor]) -> Optional[dict]:
    """Estrae contorni vettoriali, badge numerati e pin +/− in coordinate pixel proxy per l'overlay SVG zoom-adattivo."""
    if editor is None or editor.w <= 0 or editor.h <= 0:
        return None
    instances_out: list[dict] = []
    for k, inst in enumerate(editor.instances):
        if not inst.selected and not inst.mask.any():
            continue
        oid = int(getattr(inst, "obj_id", 0) or 0) or (k + 1)
        col = obj_color_rgb(oid) if inst.selected else (156, 162, 176)
        hex_col = "#{:02x}{:02x}{:02x}".format(int(col[0]), int(col[1]), int(col[2]))
        cnts, _ = cv2.findContours(inst.mask.astype(np.uint8), cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
        # Ordina per area decrescente e filtra micro-polvere; conserva almeno 1 contorno se presente
        scored: list[tuple[float, np.ndarray]] = []
        for c in cnts:
            if len(c) < 3:
                continue
            scored.append((abs(float(cv2.contourArea(c))), c))
        scored.sort(key=lambda t: t[0], reverse=True)
        polys: list[list[list[float]]] = []
        for idx_c, (area_c, c) in enumerate(scored[:64]):
            if idx_c > 0 and area_c < 2.0:
                continue
            approx = cv2.approxPolyDP(c, 0.55, True)
            pts_arr = approx if len(approx) >= 3 else c
            pts = [[round(float(p[0][0]) + 0.5, 1), round(float(p[0][1]) + 0.5, 1)] for p in pts_arr]
            if len(pts) >= 3:
                polys.append(pts)
        x0, y0, x1, y1 = [float(v) for v in inst.box]
        bw, bh = max(1.0, x1 - x0), max(1.0, y1 - y0)
        small = bw < 84.0 or bh < 84.0
        if small:
            bx = float(np.clip(x0 + bw * 0.5, 14.0, max(14.0, editor.w - 14.0)))
            by = float(np.clip(y0 - 8.0 if y0 >= 22.0 else y1 + 14.0, 14.0, max(14.0, editor.h - 14.0)))
        else:
            bx = float(np.clip(x0 + 20.0, 14.0, max(14.0, editor.w - 14.0)))
            by = float(np.clip(y0 + 20.0, 14.0, max(14.0, editor.h - 14.0)))
        instances_out.append({
            "idx": k,
            "n": oid,
            "obj_id": oid,
            "authored": bool(getattr(inst, "authored", True)),
            "selected": bool(inst.selected),
            "manual": bool(inst.manual),
            "color": hex_col,
            "bx": round(bx, 1),
            "by": round(by, 1),
            "small": small,
            "contours": polys,
        })
    points_out = [
        {"x": round(float(x) + 0.5, 1), "y": round(float(y) + 0.5, 1),
         "lab": int(lab), "inst": k, "pt": j}
        for k, inst in enumerate(editor.instances)
        for j, (x, y, lab) in enumerate(inst.points)
    ]
    return {
        "w": int(editor.w),
        "h": int(editor.h),
        "instances": instances_out,
        "points": points_out,
    }


def render_overlay(rgb: np.ndarray, editor: Optional[MaskEditor], draw_graphics: bool = True) -> np.ndarray:
    """Frame con le persone colorate (selezionate), sfondo scurito, fessure chiuse in ciano;
    se draw_graphics=True disegna anche contorni/numeri/click in raster (usato da CLI/test legacy),
    se False li delega all'overlay vettoriale SVG zoom-adattivo della UI."""
    if editor is None:
        return np.ascontiguousarray(rgb)
    img = rgb.astype(np.float32)
    closed = editor.closed_union_mask()
    if closed.any():
        img[~closed] *= 0.45
    for k, inst in enumerate(editor.instances):
        if inst.selected:
            oid = int(getattr(inst, "obj_id", 0) or 0) or (k + 1)
            col = np.array(obj_color_rgb(oid), np.float32)
            img[inst.mask] = img[inst.mask] * 0.62 + col * 0.38
    gaps = closed & ~editor.union_mask()
    if gaps.any():
        img[gaps] = img[gaps] * 0.25 + np.array(GAP_COLOR, np.float32) * 0.75
    out = np.clip(img, 0, 255).astype(np.uint8)
    if not draw_graphics:
        return out
    thick = max(2, round(max(out.shape[:2]) / 640))
    for k, inst in enumerate(editor.instances):
        if not inst.selected and not inst.mask.any():
            continue
        oid = int(getattr(inst, "obj_id", 0) or 0) or (k + 1)
        col = obj_color_rgb(oid) if inst.selected else (150, 150, 150)
        cnts, _ = cv2.findContours(inst.mask.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        cv2.drawContours(out, cnts, -1, col, thick if inst.selected else 1, cv2.LINE_AA)
        cx, cy = int(inst.box[0]) + 14 * thick, int(inst.box[1]) + 14 * thick
        cv2.circle(out, (cx, cy), 11 * thick, col, -1, cv2.LINE_AA)
        cv2.putText(out, str(oid), (cx - 6 * thick, cy + 6 * thick), cv2.FONT_HERSHEY_SIMPLEX, 0.5 * thick,
                    (0, 0, 0), max(1, thick), cv2.LINE_AA)
    pts = [p for i in editor.instances for p in i.points]
    r = 6 * thick
    for (x, y, lab) in pts:
        col = (40, 220, 70) if lab == 1 else (235, 50, 50)
        cv2.circle(out, (int(x), int(y)), r + 2, (255, 255, 255), -1, cv2.LINE_AA)
        cv2.circle(out, (int(x), int(y)), r, col, -1, cv2.LINE_AA)
        cv2.line(out, (int(x) - r // 2, int(y)), (int(x) + r // 2, int(y)), (255, 255, 255), max(1, thick // 2 + 1))
        if lab == 1:
            cv2.line(out, (int(x), int(y) - r // 2), (int(x), int(y) + r // 2), (255, 255, 255), max(1, thick // 2 + 1))
    return out


def render_red_overlay(rgb: np.ndarray, mask: Optional[np.ndarray], alpha: float = 0.45) -> np.ndarray:
    """Plate originale con tinta rossa semitrasparente sopra la maschera (stile roto Nuke)."""
    out = np.ascontiguousarray(rgb)
    if mask is None:
        return out
    m = np.asarray(mask, dtype=bool)
    if not m.any():
        return out
    a = float(np.clip(alpha, 0.0, 1.0))
    img = out.astype(np.float32)
    red = np.array((255.0, 0.0, 0.0), np.float32)
    img[m] = img[m] * (1.0 - a) + red * a
    return np.clip(img, 0, 255).astype(np.uint8)


TRIMAP_FG_RGB = (40, 110, 255)     # primo piano (255): blu
TRIMAP_UNK_RGB = (255, 140, 0)     # banda incerta (128): arancio


def render_trimap_overlay(rgb: np.ndarray, trimap: Optional[np.ndarray], alpha: float = 0.45) -> np.ndarray:
    """Plate originale con il trimap tinto sopra: primo piano blu, banda incerta arancio,
    sfondo (0) lasciato com'è. `trimap` uint8 0/128/255 alla stessa risoluzione del plate."""
    out = np.ascontiguousarray(rgb)
    if trimap is None:
        return out
    t = np.asarray(trimap)
    if t.ndim == 3:
        t = t[..., 0]
    a = float(np.clip(alpha, 0.0, 1.0))
    img = out.astype(np.float32)
    for sel, col in ((t >= 192, TRIMAP_FG_RGB), ((t >= 64) & (t < 192), TRIMAP_UNK_RGB)):
        if sel.any():
            img[sel] = img[sel] * (1.0 - a) + np.array(col, np.float32) * a
    return np.clip(img, 0, 255).astype(np.uint8)


def render_cutout(rgb: np.ndarray, alpha_u8: Optional[np.ndarray],
                  tile: int = 12, dark: int = 38, light: int = 66) -> np.ndarray:
    """Plate originale ritagliato con alpha uint8 morbido su scacchiera trasparenza scura."""
    h, w = rgb.shape[:2]
    t = max(2, int(tile))
    yy = (np.arange(h, dtype=np.int32) // t)[:, None]
    xx = (np.arange(w, dtype=np.int32) // t)[None, :]
    bg = np.where(((yy + xx) & 1) == 0, float(light), float(dark)).astype(np.float32)[..., None]
    if alpha_u8 is None:
        return np.broadcast_to(bg.astype(np.uint8), (h, w, 3)).copy()
    a8 = np.asarray(alpha_u8)
    if a8.ndim == 3:
        a8 = a8[..., 0]
    if a8.shape[:2] != (h, w):
        a8 = cv2.resize(a8, (w, h), interpolation=cv2.INTER_LINEAR)
    a = (np.clip(a8.astype(np.float32), 0.0, 255.0) / 255.0)[..., None]
    comp = rgb.astype(np.float32) * a + bg * (1.0 - a)
    return np.clip(comp.round(), 0, 255).astype(np.uint8)


def upscale_mask(mask: np.ndarray, width: int, height: int) -> np.ndarray:
    """Maschera bool a risoluzione proxy -> uint8 0/255 a risoluzione piena (bordi morbidi poi sogliati)."""
    m = mask.astype(np.float32)
    if m.shape != (height, width):
        m = cv2.resize(m, (width, height), interpolation=cv2.INTER_LINEAR)
    return np.where(m >= 0.5, 255, 0).astype(np.uint8)


SHARED_SEG = Segmenter()
