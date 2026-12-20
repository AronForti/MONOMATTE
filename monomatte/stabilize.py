"""Stabilizzazione del matte nel tempo, guidata dal flusso ottico: ferma i bordi che tremano (capelli).

Per ogni frame t il matte viene confrontato con i vicini t±1..t±r, riallineati sul frame t con il flusso ottico
(DIS di OpenCV, calcolato su una copia ridotta del video e composto passo per passo). Per ogni pixel:
  - dove l'immagine è ferma il vicino non viene spostato (il rumore del flusso non deve far tremare nulla);
  - peso di ogni vicino = distanza nel tempo (gaussiana) × somiglianza dell'immagine dopo il riallineamento:
    dove il flusso sbaglia (occlusioni, gesti veloci) il vicino non conta e resta il matte del frame;
  - media robusta dei campioni (frame + vicini): un valore che compare in un solo frame o che salta avanti e
    indietro conta poco, anche se è quello del frame stesso; il risultato resta dentro i valori dei campioni.
Si lavora solo dove i campioni non sono d'accordo (i bordi, pochi % dei pixel). Il flusso si calcola in thread
separati mentre la GPU filtra i frame precedenti.
Misure sulla clip verticale di prova 1080x1920 (capelli, raggio 2): "va e torna" frame su frame -57%, salto sul bordo fermo -51%,
bordi in movimento ammorbiditi del 5% (nessuna scia visibile); ~60 fps sul filtro in 1080x1920."""
from __future__ import annotations

from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
import threading
from typing import Callable, Iterator, Optional

import cv2
import numpy as np
import torch
import torch.nn.functional as F

from .video_io import proxy_size, read_png16

SIGMA_LUMA = 0.06      # differenza di luminanza (0..1) dopo il riallineamento oltre la quale il vicino conta poco
TAU_ROBUST = 0.3       # scarto di alpha dal centro oltre il quale un campione conta poco nella media
SIGMA_T_PER_R = 0.85   # sigma della gaussiana nel tempo = 0.85 x raggio (r=2: vicini a 1 frame 0.84, a 2 frame 0.5)
FLOW_MAX_SIDE = 640    # lato lungo della copia su cui si calcola il flusso: provati 384-1280, 640 = miglior
                       # compromesso tra flicker tolto e bordi in moto non ammorbiditi (e il più veloce dei buoni)
AGREE_EPS = 0.002      # campioni entro ~2 codici a 10 bit: il pixel è già stabile e non si tocca
ZERO_MARGIN = 1.0 / 255.0   # dove l'immagine ferma combacia quanto quella riallineata, niente spostamento:
                            # il flusso ha sempre un po' di rumore e non deve far tremare ciò che è fermo
CHUNK_PX = 1 << 21     # pixel per blocco nella fusione (limita la VRAM in 4K)


def _sample(img: torch.Tensor, pos: torch.Tensor) -> torch.Tensor:
    """img (C, h, w); pos (h', w', 2) in pixel (x, y) -> (C, h', w'), bilineare, bordo replicato."""
    _, h, w = img.shape
    g = torch.empty_like(pos)
    g[..., 0] = pos[..., 0] * (2.0 / max(w - 1, 1)) - 1.0
    g[..., 1] = pos[..., 1] * (2.0 / max(h - 1, 1)) - 1.0
    return F.grid_sample(img[None], g[None], mode="bilinear", padding_mode="border", align_corners=True)[0]


def _grid(h: int, w: int, dev) -> torch.Tensor:
    ys, xs = torch.meshgrid(torch.arange(h, device=dev, dtype=torch.float32),
                            torch.arange(w, device=dev, dtype=torch.float32), indexing="ij")
    return torch.stack([xs, ys], -1)


def _weighted_median(S: torch.Tensor, W: torch.Tensor) -> torch.Tensor:
    """S, W (N, ...) -> mediana pesata lungo N, forma (1, ...)."""
    Ss, idx = torch.sort(S, dim=0)
    c = torch.cumsum(torch.gather(W, 0, idx), 0)
    k = (c < 0.5 * c[-1:]).sum(0, keepdim=True).clamp_max_(S.shape[0] - 1)
    return torch.gather(Ss, 0, k)


def robust_merge(S: torch.Tensor, W: torch.Tensor, tau: float = TAU_ROBUST, center: str = "mean") -> torch.Tensor:
    """Campioni S (N, K) con pesi W (N, K), il campione 0 è il frame corrente -> (K,).
    Media dei campioni vicini al centro (media o mediana pesata, frame corrente compreso: un valore isolato,
    anche se è quello del frame, conta poco); a blocchi per contenere la memoria."""
    K = S.shape[1]
    out = torch.empty(K, device=S.device, dtype=S.dtype)
    for i in range(0, K, CHUNK_PX):
        s, w = S[:, i:i + CHUNK_PX], W[:, i:i + CHUNK_PX]
        if center == "median":
            c = _weighted_median(s, w)
        else:
            c = (w * s).sum(0, keepdim=True) / w.sum(0, keepdim=True).clamp_min(1e-6)
        wr = w * torch.exp(-((s - c) / tau) ** 2)
        den = wr.sum(0)
        out[i:i + CHUNK_PX] = torch.where(den > 1e-6, (wr * s).sum(0) / den.clamp_min(1e-6), s[0])
    return out


class TemporalStabilizer:
    """Filtro a finestra scorrevole: consuma alpha e frame in ordine, restituisce gli alpha stabilizzati in ordine."""

    def __init__(self, n: int, full_hw: tuple[int, int], gray_hw: tuple[int, int], radius: int = 2,
                 flow_max_side: int = FLOW_MAX_SIDE, device: Optional[torch.device] = None,
                 sigma_t: Optional[float] = None, tau: float = TAU_ROBUST, zero_prior: bool = True,
                 center: str = "mean"):
        self.n, self.r = int(n), max(0, int(radius))
        self.H, self.W = full_hw
        gray_h, gray_w = gray_hw
        self.fw, self.fh = proxy_size(gray_w, gray_h, flow_max_side)
        self.ahead = self.r + 2                    # frame letti in anticipo: il flusso si calcola mentre si filtra
        self.dev = device or torch.device("cuda" if torch.cuda.is_available() else "cpu")
        self.tau, self.zero_prior, self.center = float(tau), bool(zero_prior), center
        sig = sigma_t if sigma_t else max(0.8, SIGMA_T_PER_R * self.r)
        self.gw = {k: float(np.exp(-k * k / (2 * sig * sig))) for k in range(1, self.r + 1)}
        self.base = _grid(self.fh, self.fw, self.dev)                    # (fh, fw, 2)
        self.base_full = _grid(self.H, self.W, self.dev)                 # (H, W, 2)
        self.scale = torch.tensor([(self.W - 1) / max(self.fw - 1, 1), (self.H - 1) / max(self.fh - 1, 1)],
                                  device=self.dev).view(2, 1, 1)
        self._local = threading.local()
        self.debug: Optional[dict] = None      # se è un dict, _filter vi salva le confidenze (solo diagnosi)

    # --- flusso ottico (thread separati, un DIS per thread) ---
    def _calc_flow(self, g0: np.ndarray, g1: np.ndarray) -> np.ndarray:
        dis = getattr(self._local, "dis", None)
        if dis is None:
            dis = self._local.dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
        return dis.calc(g0, g1, None)          # g0(x) ~ g1(x + f(x))

    def _flow(self, g0: np.ndarray, g1: np.ndarray) -> torch.Tensor:
        """Flusso da g0 a g1 come tensore (2, fh, fw) (uso diretto, senza thread)."""
        return torch.from_numpy(self._calc_flow(g0, g1)).to(self.dev).permute(2, 0, 1).contiguous()

    def _get(self, d: dict, k: int) -> torch.Tensor:
        v = d[k]
        if isinstance(v, Future):
            v = torch.from_numpy(v.result()).to(self.dev).permute(2, 0, 1).contiguous()
            d[k] = v
        return v

    def _small(self, g: np.ndarray) -> np.ndarray:
        g = np.ascontiguousarray(g)
        if g.shape != (self.fh, self.fw):
            g = cv2.resize(g, (self.fw, self.fh), interpolation=cv2.INTER_AREA)
        return g

    @torch.inference_mode()
    def _upload(self, a: np.ndarray) -> torch.Tensor:
        """Alpha uint16 (H, W) -> (1, H, W) float 0..1 sulla GPU (trasferisce 2 byte/pixel)."""
        a = np.ascontiguousarray(a)
        if a.dtype == np.uint16:
            t = torch.from_numpy(a.view(np.int16)).to(self.dev).to(torch.int32) & 0xFFFF
            return (t.float() * (1.0 / 65535.0))[None]
        return torch.from_numpy(a.astype(np.float32)).to(self.dev)[None]

    def run(self, alphas: Iterator[np.ndarray], grays: Iterator[np.ndarray]) -> Iterator[tuple[int, torch.Tensor]]:
        """alphas: uint16 (H, W) in ordine; grays: uint8 (gh, gw) in ordine. Restituisce (indice, alpha (H, W)).
        (inference_mode solo dentro le singole chiamate: un `with` attorno allo yield lo lascerebbe acceso al chiamante)"""
        A, G, Gt, Ff, Fb = {}, {}, {}, {}, {}
        it_a, it_g = iter(alphas), iter(grays)
        nxt = 0
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="stab-flow") as pool:
            for t in range(self.n):
                while nxt <= min(self.n - 1, t + self.ahead):
                    A[nxt] = self._upload(next(it_a))
                    g = self._small(next(it_g))
                    G[nxt] = g
                    Gt[nxt] = torch.from_numpy(g).to(self.dev).float().div_(255.0)[None]
                    if nxt > 0 and self.r > 0:
                        Ff[nxt - 1] = pool.submit(self._calc_flow, G[nxt - 1], g)
                        Fb[nxt] = pool.submit(self._calc_flow, g, G[nxt - 1])
                    nxt += 1
                yield t, (self._filter(t, A, Gt, Ff, Fb) if self.r > 0 else A[t][0])
                for d in (A, G, Gt):
                    for k in [k for k in d if k < t + 1 - self.r]:
                        del d[k]
                for k in [k for k in Ff if k < t + 1]:
                    del Ff[k]
                for k in [k for k in Fb if k < t + 2 - self.r]:
                    del Fb[k]

    @torch.inference_mode()
    def _filter(self, t: int, A: dict, Gt: dict, Ff: dict, Fb: dict) -> torch.Tensor:
        a0 = A[t]                                                        # (1, H, W)
        vals, confs, gws = [a0], [], []
        for sign, flows in ((1, Ff), (-1, Fb)):
            acc = None
            for k in range(1, self.r + 1):
                j = t + sign * k
                if not 0 <= j < self.n:
                    break
                step = self._get(flows, t + sign * (k - 1))             # dal frame t+sign*(k-1) al frame j
                acc = step.clone() if acc is None else acc + _sample(step, self.base + acc.permute(1, 2, 0))
                pos = self.base + acc.permute(1, 2, 0)                   # dove finisce ogni pixel di t nel frame j
                inside = ((pos[..., 0] >= 0) & (pos[..., 0] <= self.fw - 1) &
                          (pos[..., 1] >= 0) & (pos[..., 1] <= self.fh - 1)).float()[None]
                diff = (Gt[t] - _sample(Gt[j], pos)).abs()
                diff = F.avg_pool2d(diff[None], 5, stride=1, padding=2, count_include_pad=False)[0]
                disp = acc
                if self.zero_prior:                                      # fermo se l'immagine ferma combacia già
                    d0 = F.avg_pool2d((Gt[t] - Gt[j]).abs()[None], 5, stride=1, padding=2,
                                      count_include_pad=False)[0]
                    still = (d0 <= diff + ZERO_MARGIN).float()
                    disp = acc * (1.0 - still)
                    diff = torch.where(still > 0, d0, diff)
                    inside = torch.maximum(inside, still)
                conf = torch.exp(-(diff / SIGMA_LUMA) ** 2) * inside     # (1, fh, fw)
                if self.debug is not None:
                    self.debug[(t, sign * k)] = (conf[0].cpu().numpy(), diff[0].cpu().numpy())
                flow_full = F.interpolate(disp[None], size=(self.H, self.W), mode="bilinear", align_corners=True)[0]
                pos_full = self.base_full + (flow_full * self.scale).permute(1, 2, 0)
                vals.append(_sample(A[j], pos_full))                     # (1, H, W) vicino riallineato
                confs.append(conf)
                gws.append(self.gw[k])
        if len(vals) == 1:
            return a0[0]
        S = torch.cat(vals, 0)                                           # (N, H, W)
        ys, xs = torch.nonzero(S.amax(0) - S.amin(0) > AGREE_EPS, as_tuple=True)
        out = a0[0].clone()
        if ys.numel():                         # solo dove i frame non sono d'accordo (bordi): di solito pochi %
            s = S[:, ys, xs]                                             # (N, K)
            pos = torch.stack([xs.float() / self.scale[0, 0, 0], ys.float() / self.scale[1, 0, 0]], -1)[None]
            w = [torch.ones_like(s[0])] + [g * _sample(c, pos)[0, 0] for c, g in zip(confs, gws)]
            out[ys, xs] = robust_merge(s, torch.stack(w, 0), self.tau, self.center)
        return out.clamp_(0.0, 1.0)


def _prefetch(paths: list[Path], depth: int = 6) -> Iterator[np.ndarray]:
    """Legge i PNG 16 bit in ordine con qualche file in anticipo (memoria limitata anche in 4K)."""
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="stab-read") as pool:
        q: deque = deque()
        i = 0
        while i < len(paths) or q:
            while i < len(paths) and len(q) < depth:
                q.append(pool.submit(read_png16, paths[i]))
                i += 1
            yield q.popleft().result()


def stabilize_alpha_dir(alpha_dir: Path, n: int, proxy_frames, full_hw: tuple[int, int], radius: int, sink,
                        progress: Optional[Callable[[int, int], None]] = None,
                        cancel: Optional[Callable[[], bool]] = None) -> None:
    """Stabilizza la sequenza alpha_dir/000000.png.. (PNG 16 bit) e passa ogni frame a sink.put(indice, alpha).
    proxy_frames: frame RGB uint8 a risoluzione proxy (per il flusso ottico), indicizzabili 0..n-1."""
    gh, gw = np.asarray(proxy_frames[0]).shape[:2]
    stab = TemporalStabilizer(n, full_hw, (gh, gw), radius)
    alphas = _prefetch([Path(alpha_dir) / f"{i:06d}.png" for i in range(n)])
    grays = (cv2.cvtColor(np.asarray(proxy_frames[i]), cv2.COLOR_RGB2GRAY) for i in range(n))
    for t, a in stab.run(alphas, grays):
        if cancel and cancel():
            raise InterruptedError("Interrotto dall'utente.")
        sink.put(t, a)
        if progress and (t % 5 == 0 or t == n - 1):
            progress(t + 1, n)
