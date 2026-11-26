import React, { useRef, useState } from 'react';
import { CropBox } from '../types';

interface CropEditorCanvasProps {
  frameUrl: string | null;
  facecamCrop: CropBox;
  gameplayCrop: CropBox;
  onChangeFacecam: (next: CropBox) => void;
  onChangeGameplay: (next: CropBox) => void;
}

type DragTarget = 'facecam' | 'gameplay';
type DragHandle = 'move' | 'nw' | 'ne' | 'sw' | 'se';

interface DragState {
  target: DragTarget;
  handle: DragHandle;
  startX: number;
  startY: number;
  initialBox: CropBox;
}

const clampBox = (b: CropBox): CropBox => {
  const w = Math.max(0.08, Math.min(1.0, b.w));
  const h = Math.max(0.08, Math.min(1.0, b.h));
  const x = Math.max(0.0, Math.min(1.0 - w, b.x));
  const y = Math.max(0.0, Math.min(1.0 - h, b.y));
  return {
    x: +x.toFixed(4),
    y: +y.toFixed(4),
    w: +w.toFixed(4),
    h: +h.toFixed(4),
    xPct: +x.toFixed(4),
    yPct: +y.toFixed(4),
    wPct: +w.toFixed(4),
    hPct: +h.toFixed(4),
  };
};

export const CropEditorCanvas: React.FC<CropEditorCanvasProps> = ({
  frameUrl,
  facecamCrop,
  gameplayCrop,
  onChangeFacecam,
  onChangeGameplay,
}) => {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [drag, setDrag] = useState<DragState | null>(null);

  const startDrag = (
    e: React.PointerEvent,
    target: DragTarget,
    handle: DragHandle,
    box: CropBox
  ) => {
    e.preventDefault();
    e.stopPropagation();
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    setDrag({
      target,
      handle,
      startX: e.clientX,
      startY: e.clientY,
      initialBox: { ...box },
    });
  };

  const handlePointerMove = (e: React.PointerEvent) => {
    if (!drag || !containerRef.current) return;
    const rect = containerRef.current.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;

    const dx = (e.clientX - drag.startX) / rect.width;
    const dy = (e.clientY - drag.startY) / rect.height;
    const b = drag.initialBox;
    let nx = b.x;
    let ny = b.y;
    let nw = b.w;
    let nh = b.h;

    if (drag.handle === 'move') {
      nx = b.x + dx;
      ny = b.y + dy;
    } else {
      if (drag.handle.includes('e')) {
        nw = Math.max(0.08, Math.min(1.0 - b.x, b.w + dx));
      }
      if (drag.handle.includes('s')) {
        nh = Math.max(0.08, Math.min(1.0 - b.y, b.h + dy));
      }
      if (drag.handle.includes('w')) {
        const right = b.x + b.w;
        nx = Math.max(0.0, Math.min(right - 0.08, b.x + dx));
        nw = right - nx;
      }
      if (drag.handle.includes('n')) {
        const bottom = b.y + b.h;
        ny = Math.max(0.0, Math.min(bottom - 0.08, b.y + dy));
        nh = bottom - ny;
      }
    }

    const updated = clampBox({ x: nx, y: ny, w: nw, h: nh });
    if (drag.target === 'facecam') {
      onChangeFacecam(updated);
    } else {
      onChangeGameplay(updated);
    }
  };

  const handlePointerUp = () => {
    setDrag(null);
  };

  const renderBox = (
    target: DragTarget,
    box: CropBox,
    label: string,
    accentClass: string,
    badgeBg: string
  ) => (
    <div
      onPointerDown={(e) => startDrag(e, target, 'move', box)}
      style={{
        left: `${box.x * 100}%`,
        top: `${box.y * 100}%`,
        width: `${box.w * 100}%`,
        height: `${box.h * 100}%`,
      }}
      className={`absolute border-2 ${accentClass} bg-black/15 cursor-move select-none group`}
    >
      <div
        className={`absolute -top-6 left-0 px-2 py-0.5 rounded text-[10px] font-bold tracking-wide text-black whitespace-nowrap ${badgeBg}`}
      >
        {label} ({Math.round(box.w * 100)}% × {Math.round(box.h * 100)}%)
      </div>

      {(['nw', 'ne', 'sw', 'se'] as DragHandle[]).map((h) => {
        const pos =
          h === 'nw'
            ? '-top-1.5 -left-1.5 cursor-nwse-resize'
            : h === 'ne'
            ? '-top-1.5 -right-1.5 cursor-nesw-resize'
            : h === 'sw'
            ? '-bottom-1.5 -left-1.5 cursor-nesw-resize'
            : '-bottom-1.5 -right-1.5 cursor-nwse-resize';
        return (
          <div
            key={h}
            onPointerDown={(e) => startDrag(e, target, h, box)}
            className={`absolute w-3 h-3 rounded-sm ${badgeBg} border border-black shadow ${pos}`}
          />
        );
      })}
    </div>
  );

  return (
    <div className="space-y-2">
      <div
        ref={containerRef}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onPointerCancel={handlePointerUp}
        className="relative w-full aspect-video rounded-xl overflow-hidden bg-zinc-950 border border-white/15 select-none"
      >
        {frameUrl ? (
          <img
            src={frameUrl}
            alt="Extracted 16:9 clip frame"
            draggable={false}
            className="w-full h-full object-cover pointer-events-none"
          />
        ) : (
          <div className="w-full h-full flex items-center justify-center text-xs text-zinc-500">
            No cached 16:9 source frame available — drag boxes to configure crop ratios
          </div>
        )}

        {renderBox('gameplay', gameplayCrop, 'Gameplay area', 'border-amber-400', 'bg-amber-400')}
        {renderBox('facecam', facecamCrop, 'Facecam area', 'border-cyan-400', 'bg-cyan-400')}
      </div>

      <div className="flex items-center justify-between text-[11px] text-zinc-400 font-mono">
        <span>
          <span className="text-cyan-400 font-semibold">Facecam:</span> x={(facecamCrop.x * 100).toFixed(1)}%
          {' '}y={(facecamCrop.y * 100).toFixed(1)}% w={(facecamCrop.w * 100).toFixed(1)}% h={(facecamCrop.h * 100).toFixed(1)}%
        </span>
        <span>
          <span className="text-amber-400 font-semibold">Gameplay:</span> x={(gameplayCrop.x * 100).toFixed(1)}%
          {' '}w={(gameplayCrop.w * 100).toFixed(1)}%
        </span>
      </div>
    </div>
  );
};
