import { useEffect, useState } from 'react';
import { BarChart3, CheckCircle2, FileText, ShieldCheck } from 'lucide-react';
import type { PaperTradeRecord } from '../types';

interface AblationRow {
  variant_key: string;
  variant_label: string;
  clusters_evaluated: number;
  false_arb_count: number;
  fake_profit_usd: number;
  missed_opportunities: number;
  profit_overestimation_usd: number;
  true_valid_profit_usd: number;
}

interface AblationReport {
  generated_at: string;
  dataset: {
    total_clusters: number;
    live_polymarket_clusters: number;
    curated_stress_clusters: number;
  };
  latency_summary_ms?: {
    avg_clob_fetch_ms: number;
    avg_z3_lp_gate_ms: number;
    max_z3_lp_gate_ms: number;
    avg_data_to_submit_ms: number;
  };
  summary: AblationRow[];
}

interface GoldEval {
  total_pairs: number;
  tp: number;
  fp: number;
  fn: number;
  tn: number;
  precision: number;
  recall: number;
  f1: number;
  accuracy: number;
  temporal_guardrail_catches: number;
  rule_traps_tested: number;
  rule_traps_blocked: number;
}

export function EvidenceView() {
  const [ablation, setAblation] = useState<AblationReport | null>(null);
  const [gold, setGold] = useState<GoldEval | null>(null);
  const [ledger, setLedger] = useState<PaperTradeRecord[]>([]);
  const [ledgerFilter, setLedgerFilter] = useState<string>('all');

  useEffect(() => {
    fetch('/api/ablation').then((r) => (r.ok ? r.json() : null)).then(setAblation).catch(() => null);
    fetch('/api/gold-eval').then((r) => (r.ok ? r.json() : null)).then(setGold).catch(() => null);
  }, []);

  useEffect(() => {
    const q = ledgerFilter === 'all' ? '' : `?source=${ledgerFilter}`;
    fetch(`/api/ledger${q}`)
      .then((r) => (r.ok ? r.json() : { records: [] }))
      .then((d) => setLedger(d.records || []))
      .catch(() => setLedger([]));
  }, [ledgerFilter]);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {/* Human-Labeled Gold Set & Hot-Path Telemetry Summary */}
      <div className="metrics-row">
        <div className="metric-box">
          <div className="metric-label">Human-Labeled Precision (n={gold?.total_pairs ?? 30})</div>
          <div className="metric-val mono positive">
            {gold ? `${(gold.precision * 100).toFixed(1)}%` : '—'}
          </div>
        </div>
        <div className="metric-box">
          <div className="metric-label">Human-Labeled Recall / F1</div>
          <div className="metric-val mono positive">
            {gold ? `${(gold.recall * 100).toFixed(1)}% / ${(gold.f1 * 100).toFixed(1)}%` : '—'}
          </div>
        </div>
        <div className="metric-box">
          <div className="metric-label">Z3 + LP + Gate (Deterministic)</div>
          <div className="metric-val mono" style={{ color: '#38bdf8' }}>
            {ablation?.latency_summary_ms ? `${ablation.latency_summary_ms.avg_z3_lp_gate_ms.toFixed(1)} ms` : '—'}
          </div>
        </div>
        <div className="metric-box">
          <div className="metric-label">Hot-Path (CLOB + LP, Cached LLM)</div>
          <div className="metric-val mono">
            {ablation?.latency_summary_ms ? `${ablation.latency_summary_ms.avg_data_to_submit_ms.toFixed(1)} ms` : '—'}
          </div>
        </div>
      </div>

      {/* 4-Variant Controlled Ablation Table */}
      <div className="panel">
        <div className="panel-header">
          <div className="panel-title">
            <BarChart3 size={14} />
            4-Variant Controlled Ablation Study
          </div>
          {ablation && (
            <span className="mono" style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>
              {ablation.dataset.total_clusters} clusters ({ablation.dataset.live_polymarket_clusters} live +{' '}
              {ablation.dataset.curated_stress_clusters} curated)
            </span>
          )}
        </div>
        <div className="panel-body" style={{ padding: 0 }}>
          <table className="data-table">
            <thead>
              <tr>
                <th>Configuration</th>
                <th>False Arb Count ↓</th>
                <th>Fake Profit ($) ↓</th>
                <th>Missed Multi-Hop ↓</th>
                <th>Profit Overestimation ↓</th>
                <th>True Executable Profit ↑</th>
              </tr>
            </thead>
            <tbody>
              {(ablation?.summary || []).map((row) => {
                const isFull = row.variant_key === '1_full_system';
                return (
                  <tr key={row.variant_key} style={isFull ? { background: 'rgba(16,185,129,0.06)' } : undefined}>
                    <td style={{ fontWeight: isFull ? 700 : 500 }}>
                      {isFull && <ShieldCheck size={13} color="#10b981" style={{ marginRight: 6, verticalAlign: -2 }} />}
                      {row.variant_label}
                    </td>
                    <td className="mono" style={{ color: row.false_arb_count > 0 ? '#f87171' : '#34d399' }}>
                      {row.false_arb_count}
                    </td>
                    <td className="mono" style={{ color: row.fake_profit_usd > 0 ? '#f87171' : 'var(--text-secondary)' }}>
                      ${row.fake_profit_usd.toFixed(2)}
                    </td>
                    <td className="mono" style={{ color: row.missed_opportunities > 0 ? '#fbbf24' : '#34d399' }}>
                      {row.missed_opportunities}
                    </td>
                    <td className="mono" style={{ color: row.profit_overestimation_usd > 0 ? '#fbbf24' : '#34d399' }}>
                      +${row.profit_overestimation_usd.toFixed(2)}
                    </td>
                    <td className="mono" style={{ fontWeight: 700, color: '#34d399' }}>
                      ${row.true_valid_profit_usd.toFixed(2)}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      {/* SHA-256 Hash-Chained Audit Ledger */}
      <div className="panel">
        <div className="panel-header">
          <div className="panel-title">
            <FileText size={14} />
            SHA-256 Verifiable Paper Trading &amp; Circuit-Break Ledger
          </div>
          <div className="nav-tabs">
            {['all', 'live', 'curated', 'sandbox'].map((src) => (
              <button
                key={src}
                className={`nav-tab ${ledgerFilter === src ? 'active' : ''}`}
                onClick={() => setLedgerFilter(src)}
                style={{ padding: '3px 9px', fontSize: 11.5 }}
              >
                {src.toUpperCase()}
              </button>
            ))}
          </div>
        </div>
        <div className="panel-body" style={{ padding: 0 }}>
          <table className="data-table">
            <thead>
              <tr>
                <th>Trade ID</th>
                <th>Source</th>
                <th>Cluster</th>
                <th>Decision</th>
                <th>Min Profit t*</th>
                <th>Actor</th>
                <th>SHA-256 Chain</th>
              </tr>
            </thead>
            <tbody>
              {ledger.length === 0 ? (
                <tr>
                  <td colSpan={7} style={{ textAlign: 'center', color: 'var(--text-muted)', padding: 18 }}>
                    No records in this source bucket yet.
                  </td>
                </tr>
              ) : (
                ledger.map((rec) => (
                  <tr key={rec.trade_id}>
                    <td className="mono" style={{ fontWeight: 600 }}>
                      {rec.trade_id}
                    </td>
                    <td>
                      <span className={`badge ${rec.source === 'live' ? 'badge-live' : 'badge-notrade'}`}>
                        {rec.source.toUpperCase()}
                      </span>
                    </td>
                    <td style={{ fontSize: 12 }}>{rec.title}</td>
                    <td>
                      <span
                        className={`badge ${
                          rec.decision.includes('EXECUTE') || rec.decision.includes('APPROVED')
                            ? 'badge-auto'
                            : rec.decision.includes('REJECT')
                            ? 'badge-reject'
                            : 'badge-human'
                        }`}
                      >
                        {rec.decision}
                      </span>
                    </td>
                    <td className="mono" style={{ color: rec.guaranteed_min_profit > 0 ? '#34d399' : 'var(--text-muted)' }}>
                      ${rec.guaranteed_min_profit.toFixed(2)}
                    </td>
                    <td className="mono" style={{ fontSize: 11.5 }}>
                      <CheckCircle2 size={11} style={{ marginRight: 4, verticalAlign: -1 }} />
                      {rec.approved_by}
                    </td>
                    <td className="mono" style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>
                      {rec.prev_hash.slice(0, 7)} → <strong style={{ color: 'var(--text-secondary)' }}>{rec.entry_hash.slice(0, 10)}</strong>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
