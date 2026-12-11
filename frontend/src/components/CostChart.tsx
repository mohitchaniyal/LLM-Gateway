import { useEffect, useRef, useState } from "react";
import { fmtDay, fmtNum, fmtUsd, fmtUsdShort } from "../format";

interface Point {
  day: string;
  cost: number;
  requests: number;
}

const HEIGHT = 200;
const PAD = { top: 12, right: 8, bottom: 24, left: 56 };

function niceMax(v: number): number {
  if (v <= 0) return 1;
  const exp = 10 ** Math.floor(Math.log10(v));
  for (const m of [1, 2, 2.5, 5, 10]) if (m * exp >= v) return m * exp;
  return 10 * exp;
}

/** Column path: square at the baseline, 4px rounded data-end. */
function column(x: number, y: number, w: number, h: number): string {
  const r = Math.min(4, w / 2, h);
  return `M${x},${y + h} V${y + r} Q${x},${y} ${x + r},${y} H${x + w - r} Q${x + w},${y} ${x + w},${y + r} V${y + h} Z`;
}

/** Daily cost, one series. The usage table below it is the table view. */
export function CostChart({ data }: { data: Point[] }) {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(600);
  const [hover, setHover] = useState<number | null>(null);

  useEffect(() => {
    if (!ref.current) return;
    const ro = new ResizeObserver(([e]) => setWidth(e.contentRect.width));
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, []);

  const total = data.reduce((a, d) => a + d.cost, 0);
  const max = niceMax(Math.max(...data.map((d) => d.cost), 0));
  const plotW = Math.max(width - PAD.left - PAD.right, 50);
  const plotH = HEIGHT - PAD.top - PAD.bottom;
  const slot = plotW / Math.max(data.length, 1);
  const barW = Math.max(Math.min(24, slot - 2), 1);
  const y = (v: number) => PAD.top + plotH - (v / max) * plotH;
  const ticks = [0, max / 2, max];
  const labelEvery = Math.ceil(data.length / 6);

  return (
    <div className="chart" ref={ref}>
      <svg
        height={HEIGHT}
        role="img"
        aria-label={`Daily cost over ${data.length} days, total ${fmtUsd(total)}`}
      >
        {ticks.map((t) => (
          <g key={t}>
            <line
              className="gridline"
              x1={PAD.left}
              x2={PAD.left + plotW}
              y1={y(t)}
              y2={y(t)}
            />
            <text
              className="axis-label"
              x={PAD.left - 8}
              y={y(t) + 4}
              textAnchor="end"
            >
              {fmtUsdShort(t)}
            </text>
          </g>
        ))}
        {data.map((d, i) => {
          const x = PAD.left + i * slot + (slot - barW) / 2;
          const h = (d.cost / max) * plotH;
          return (
            <g
              key={d.day}
              onMouseEnter={() => setHover(i)}
              onMouseLeave={() => setHover(null)}
            >
              {/* hit target: the whole slot, taller than the mark */}
              <rect
                className="hit"
                x={PAD.left + i * slot}
                y={PAD.top}
                width={slot}
                height={plotH}
              />
              {h > 0 && (
                <path
                  className={`bar${hover === i ? " hover" : ""}`}
                  d={column(x, y(d.cost), barW, h)}
                />
              )}
              {i % labelEvery === 0 && (
                <text
                  className="axis-label"
                  x={PAD.left + i * slot + slot / 2}
                  y={HEIGHT - 6}
                  textAnchor="middle"
                >
                  {fmtDay(d.day)}
                </text>
              )}
            </g>
          );
        })}
      </svg>
      {hover !== null && (
        <div
          className="tooltip"
          style={{
            left: PAD.left + hover * slot + slot / 2,
            top: y(data[hover].cost) - 6,
          }}
        >
          <strong>{fmtDay(data[hover].day)}</strong>
          <div>{fmtUsd(data[hover].cost)}</div>
          <div className="muted">{fmtNum(data[hover].requests)} requests</div>
        </div>
      )}
      {total === 0 && (
        <div className="muted small" style={{ textAlign: "center" }}>
          No usage in this period yet. Usage rolls up every 5 minutes.
        </div>
      )}
    </div>
  );
}
