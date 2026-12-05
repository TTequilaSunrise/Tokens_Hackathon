import { GitBranch } from 'lucide-react';
import type { OpportunityCluster } from '../types';

interface Props {
  cluster: OpportunityCluster;
}

export function LogicGraph({ cluster }: Props) {
  const markets = cluster.markets;
  const edges = cluster.edges;

  const width = 560;
  const height = markets.length <= 2 ? 200 : 250;

  // Deterministic clean horizontal/arc node layout
  const positions: Record<string, { x: number; y: number }> = {};
  markets.forEach((m, idx) => {
    const count = markets.length;
    if (count === 2) {
      positions[m.id] = { x: idx === 0 ? 125 : 435, y: 100 };
    } else if (count === 3) {
      const coords = [
        { x: 100, y: 155 },
        { x: 280, y: 65 },
        { x: 460, y: 155 },
      ];
      positions[m.id] = coords[idx];
    } else {
      const cols = 2;
      const col = idx % cols;
      const row = Math.floor(idx / cols);
      positions[m.id] = { x: col === 0 ? 130 : 430, y: row === 0 ? 68 : 185 };
    }
  });

  return (
    <div className="panel">
      <div className="panel-header">
        <div className="panel-title">
          <GitBranch size={14} />
          Event Knowledge Graph &amp; Z3 Constraints
        </div>
        <div style={{ display: 'flex', gap: 10, fontSize: 11, color: 'var(--text-muted)' }}>
          <span style={{ color: '#38bdf8' }}>— LLM Discovery</span>
          <span style={{ color: '#10b981' }}>- - Z3 Transitive</span>
          <span style={{ color: '#ef4444' }}>✕ Verifier Deleted</span>
        </div>
      </div>

      <div className="panel-body">
        <div
          style={{
            background: 'var(--bg-inset)',
            border: '1px solid var(--border-subtle)',
            borderRadius: 'var(--radius-sm)',
            padding: 8,
            marginBottom: 12,
          }}
        >
          <svg viewBox={`0 0 ${width} ${height}`} style={{ width: '100%', height: 'auto', display: 'block' }}>
            <defs>
              <marker id="arrow-llm" markerWidth="8" markerHeight="8" refX="7" refY="3" orient="auto">
                <path d="M0,0 L0,6 L7,3 z" fill="#38bdf8" />
              </marker>
              <marker id="arrow-z3" markerWidth="8" markerHeight="8" refX="7" refY="3" orient="auto">
                <path d="M0,0 L0,6 L7,3 z" fill="#10b981" />
              </marker>
              <marker id="arrow-rej" markerWidth="8" markerHeight="8" refX="7" refY="3" orient="auto">
                <path d="M0,0 L0,6 L7,3 z" fill="#ef4444" />
              </marker>
            </defs>

            {edges.map((e, i) => {
              const p1 = positions[e.source];
              const p2 = positions[e.target];
              if (!p1 || !p2) return null;

              const dx = p2.x - p1.x;
              const dy = p2.y - p1.y;
              const dist = Math.hypot(dx, dy) || 1;
              const pad = 68;
              const x1 = p1.x + (dx / dist) * pad;
              const y1 = p1.y + (dy / dist) * (pad * 0.48);
              const x2 = p2.x - (dx / dist) * pad;
              const y2 = p2.y - (dy / dist) * (pad * 0.48);

              const isZ3 = e.inferred_by === 'Z3_TRANSITIVE';
              const isRej = e.rejected;
              const stroke = isRej ? '#ef4444' : isZ3 ? '#10b981' : '#38bdf8';
              const marker = isRej ? 'url(#arrow-rej)' : isZ3 ? 'url(#arrow-z3)' : 'url(#arrow-llm)';

              const mx = (x1 + x2) / 2;
              const my = (y1 + y2) / 2 + (isZ3 ? 22 : -10);

              return (
                <g key={`${e.source}-${e.target}-${i}`}>
                  <line
                    x1={x1}
                    y1={y1}
                    x2={x2}
                    y2={y2}
                    stroke={stroke}
                    strokeWidth={isRej ? 2 : 1.8}
                    strokeDasharray={isZ3 || isRej ? '5,4' : undefined}
                    markerEnd={marker}
                    opacity={isRej ? 0.7 : 0.9}
                  />
                  <rect
                    x={mx - 44}
                    y={my - 10}
                    width={88}
                    height={18}
                    rx={4}
                    fill="#0d1118"
                    stroke={stroke}
                    strokeWidth={0.75}
                  />
                  <text
                    x={mx}
                    y={my + 3}
                    textAnchor="middle"
                    fill={stroke}
                    fontSize="9.5"
                    fontFamily="JetBrains Mono, monospace"
                    fontWeight={600}
                    textDecoration={isRej ? 'line-through' : undefined}
                  >
                    {e.relation === 'MUTUALLY_EXCLUSIVE' ? 'MUTEX' : e.relation}
                  </text>
                </g>
              );
            })}

            {markets.map((m) => {
              const pos = positions[m.id];
              if (!pos) return null;
              const shortQ = m.question.length > 26 ? `${m.question.slice(0, 25)}…` : m.question;
              return (
                <g key={m.id} transform={`translate(${pos.x - 76}, ${pos.y - 32})`}>
                  <rect
                    width={152}
                    height={64}
                    rx={7}
                    fill="#141b26"
                    stroke="rgba(255,255,255,0.16)"
                    strokeWidth={1}
                  />
                  <text
                    x={10}
                    y={17}
                    fill="#34d399"
                    fontSize="10"
                    fontFamily="JetBrains Mono, monospace"
                    fontWeight={700}
                  >
                    {m.id.toUpperCase()}
                  </text>
                  <text
                    x={142}
                    y={17}
                    textAnchor="end"
                    fill="#98a6b8"
                    fontSize="9.5"
                    fontFamily="JetBrains Mono, monospace"
                  >
                    Y:{Math.round(m.yes_ask * 100)}¢ · N:{Math.round(m.no_ask * 100)}¢
                  </text>
                  <text x={10} y={36} fill="#eef2f6" fontSize="10.5" fontWeight={500}>
                    {shortQ}
                  </text>
                  <text
                    x={10}
                    y={53}
                    fill="#657489"
                    fontSize="9.5"
                    fontFamily="JetBrains Mono, monospace"
                  >
                    L2 Depth: {Math.round(m.yes_liquidity)}Y / {Math.round(m.no_liquidity)}N
                  </text>
                </g>
              );
            })}
          </svg>
        </div>

        <div className="section-label">Market Orderbooks (Exact L2 Ask Levels)</div>
        <table className="data-table">
          <thead>
            <tr>
              <th>ID</th>
              <th>Contract Question</th>
              <th>YES Asks (L0–L2)</th>
              <th>NO Asks (L0–L2)</th>
            </tr>
          </thead>
          <tbody>
            {markets.map((m) => (
              <tr key={m.id}>
                <td className="mono" style={{ fontWeight: 700, color: '#34d399' }}>
                  {m.id}
                </td>
                <td style={{ fontSize: 12 }}>{m.question}</td>
                <td className="mono" style={{ fontSize: 11.5, color: 'var(--text-secondary)' }}>
                  {(m.yes_asks.length ? m.yes_asks : [{ price: m.yes_ask, size: m.yes_liquidity }])
                    .map((l) => `${Math.round(l.price * 100)}¢×${Math.round(l.size)}`)
                    .join(', ')}
                </td>
                <td className="mono" style={{ fontSize: 11.5, color: 'var(--text-secondary)' }}>
                  {(m.no_asks.length ? m.no_asks : [{ price: m.no_ask, size: m.no_liquidity }])
                    .map((l) => `${Math.round(l.price * 100)}¢×${Math.round(l.size)}`)
                    .join(', ')}
                </td>
              </tr>
            ))}
          </tbody>
        </table>

        <div className="section-label">Logical Edge Audit Trail</div>
        {edges.length === 0 ? (
          <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>No strict logical edges proposed.</div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {edges.map((e, i) => (
              <div
                key={i}
                style={{
                  fontSize: 12,
                  padding: '7px 10px',
                  borderRadius: 'var(--radius-sm)',
                  background: 'var(--bg-inset)',
                  border: `1px solid ${e.rejected ? 'rgba(239,68,68,0.3)' : 'var(--border-subtle)'}`,
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 3 }}>
                  <span className="mono" style={{ fontWeight: 600 }}>
                    {e.source} → {e.target} ({e.relation})
                  </span>
                  <span
                    className={`badge ${
                      e.rejected ? 'badge-reject' : e.inferred_by === 'Z3_TRANSITIVE' ? 'badge-auto' : 'badge-live'
                    }`}
                  >
                    {e.rejected ? 'DELETED' : e.inferred_by}
                  </span>
                </div>
                <div style={{ color: 'var(--text-secondary)', fontSize: 11.5 }}>{e.reasoning}</div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
