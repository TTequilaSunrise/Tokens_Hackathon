import { useEffect, useRef, useState } from 'react';
import { Pause, Play, Radio, Zap } from 'lucide-react';
import type { StreamTick } from '../types';

function decisionBadgeClass(dec?: string) {
  if (dec === 'AUTO_EXECUTE') return 'badge badge-auto';
  if (dec === 'HUMAN_APPROVAL') return 'badge badge-human';
  if (dec === 'REJECTED') return 'badge badge-reject';
  return 'badge badge-notrade';
}

function feedBadge(t: StreamTick): { cls: string; label: string } {
  if (t.stream_type === 'LIVE_CLOB_TICK') return { cls: 'badge-live', label: 'LIVE TICK' };
  if (t.stream_type === 'REPLAY_FRAME') {
    return t.source === 'curated'
      ? { cls: 'badge-human', label: 'CURATED' }
      : { cls: 'badge-notrade', label: 'RECORDED' };
  }
  return { cls: 'badge-notrade', label: 'FORWARD LOG' };
}

export function StreamingBoard() {
  const [ticks, setTicks] = useState<StreamTick[]>([]);
  const [paused, setPaused] = useState(false);
  const [connected, setConnected] = useState(false);
  const [liveCount, setLiveCount] = useState(0);
  const pausedRef = useRef(false);
  const isReplay = ticks.some((t) => t.stream_type === 'REPLAY_FRAME');

  useEffect(() => {
    pausedRef.current = paused;
  }, [paused]);

  useEffect(() => {
    const es = new EventSource('/api/stream');
    es.onopen = () => setConnected(true);
    es.onerror = () => setConnected(false);
    es.onmessage = (ev) => {
      if (pausedRef.current) return;
      try {
        const parsed: StreamTick = JSON.parse(ev.data);
        if (parsed.stream_type === 'HEARTBEAT') return;
        setConnected(true);
        if (parsed.stream_type === 'LIVE_CLOB_TICK' || parsed.stream_type === 'REPLAY_FRAME') {
          setLiveCount((c) => c + 1);
        }
        setTicks((prev) => [parsed, ...prev].slice(0, 40));
      } catch {
        // ignore malformed chunk
      }
    };
    return () => {
      es.close();
    };
  }, []);

  return (
    <section className="panel" aria-label="Live Streaming Market Board">
      <div className="panel-header">
        <div className="panel-title">
          <Radio size={14} />
          {isReplay ? 'Recorded Polymarket L2 Replay (offline, SSE)' : 'Live Polymarket L2 Streaming Board (SSE)'}
          <span
            className={`badge ${connected && !paused ? 'badge-auto' : 'badge-notrade'}`}
            style={{ marginLeft: 6 }}
          >
            <span className={`stream-dot ${!connected || paused ? 'paused' : ''}`} />
            {paused ? 'PAUSED' : connected ? 'STREAMING' : 'CONNECTING'}
          </span>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
          <span className="mono" style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>
            {isReplay ? 'Replayed ticks' : 'Live ticks'}: <strong style={{ color: 'var(--text-primary)' }}>{liveCount}</strong> · Buffer:{' '}
            {ticks.length}
          </span>
          <button
            id="btn-stream-toggle"
            className="btn"
            onClick={() => setPaused((p) => !p)}
            style={{ padding: '4px 10px', fontSize: 11.5 }}
          >
            {paused ? <Play size={12} /> : <Pause size={12} />}
            {paused ? 'Resume' : 'Pause'}
          </button>
        </div>
      </div>

      <div className="stream-scroll">
        <table className="data-table">
          <thead>
            <tr>
              <th>Time (UTC)</th>
              <th>Feed</th>
              <th>Event Cluster</th>
              <th>Best Spread vs $1.00</th>
              <th>LP t*</th>
              <th>Z3 + LP Latency</th>
              <th>Decision</th>
              <th>Proof Hash</th>
            </tr>
          </thead>
          <tbody>
            {ticks.length === 0 ? (
              <tr>
                <td colSpan={8} style={{ textAlign: 'center', color: 'var(--text-muted)', padding: 20 }}>
                  Connecting to SSE stream /api/stream (real Polymarket L2 orderbooks + hot-path Z3/LP)...
                </td>
              </tr>
            ) : (
              ticks.map((t, idx) => {
                const timeStr = t.snapshot_at ? t.snapshot_at.slice(11, 19) : '--:--:--';
                const z3Ms = t.latency_ms?.z3_lp_gate_ms;
                const hotMs = t.latency_ms?.data_to_submit_ms;
                return (
                  <tr
                    key={`${t.snapshot_at}-${t.cluster_id}-${idx}`}
                    className={idx === 0 && t.stream_type !== 'REPLAY_SNAPSHOT' ? 'tick-new' : ''}
                  >
                    <td className="mono" style={{ color: 'var(--text-secondary)' }}>
                      {timeStr}
                    </td>
                    <td>
                      <span className={`badge ${feedBadge(t).cls}`}>{feedBadge(t).label}</span>
                    </td>
                    <td style={{ fontWeight: 500, maxWidth: 270, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {t.title || t.cluster_id}
                    </td>
                    <td className="mono">
                      {t.min_spread_cost != null ? (
                        <span
                          style={{
                            color: t.min_spread_cost < 1.0 ? '#34d399' : 'var(--text-secondary)',
                          }}
                        >
                          ${t.min_spread_cost.toFixed(4)}
                        </span>
                      ) : (
                        <span style={{ color: 'var(--text-muted)' }}>—</span>
                      )}
                    </td>
                    <td
                      className="mono"
                      style={{
                        fontWeight: 600,
                        color: (t.t_star ?? 0) > 0 ? '#34d399' : 'var(--text-secondary)',
                      }}
                    >
                      ${(t.t_star ?? 0).toFixed(2)}
                    </td>
                    <td className="mono" style={{ fontSize: 11.5 }}>
                      {z3Ms != null ? (
                        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4, color: '#38bdf8' }}>
                          <Zap size={11} />
                          {z3Ms.toFixed(1)}ms
                          {hotMs != null && (
                            <span style={{ color: 'var(--text-muted)' }}>({hotMs.toFixed(0)}ms e2e)</span>
                          )}
                        </span>
                      ) : (
                        <span style={{ color: 'var(--text-muted)' }}>—</span>
                      )}
                    </td>
                    <td>
                      <span className={decisionBadgeClass(t.decision)}>{t.decision || 'NO_TRADE'}</span>
                    </td>
                    <td className="mono" style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                      {t.certificate_hash || '—'}
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}
