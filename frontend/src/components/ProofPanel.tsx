import { CheckCircle2, FileCheck2, ShieldAlert, ShieldCheck, XCircle } from 'lucide-react';
import type { OpportunityCluster } from '../types';

interface Props {
  cluster: OpportunityCluster;
  onApprove?: (clusterId: string) => void;
  onReject?: (clusterId: string) => void;
  actionMsg?: string | null;
}

export function ProofPanel({ cluster, onApprove, onReject, actionMsg }: Props) {
  const { authority, verification, optimization, proof_certificate } = cluster;
  const marketIds = cluster.markets.map((m) => m.id);

  const badgeClass =
    authority.decision === 'AUTO_EXECUTE'
      ? 'badge-auto'
      : authority.decision === 'HUMAN_APPROVAL'
      ? 'badge-human'
      : authority.decision === 'REJECTED'
      ? 'badge-reject'
      : 'badge-notrade';

  const calloutClass =
    authority.decision === 'AUTO_EXECUTE'
      ? 'callout callout-success'
      : authority.decision === 'HUMAN_APPROVAL'
      ? 'callout callout-amber'
      : authority.decision === 'REJECTED'
      ? 'callout callout-danger'
      : 'callout';

  return (
    <div className="panel">
      <div className="panel-header">
        <div className="panel-title">
          <FileCheck2 size={14} />
          Proof-Carrying Decision &amp; Verification
        </div>
        <span className={`badge ${badgeClass}`}>
          {authority.risk_tier} RISK · {authority.decision}
        </span>
      </div>

      <div className="panel-body">
        <div className="metrics-row">
          <div className="metric-box">
            <div className="metric-label">LP Optimum t*</div>
            <div className={`metric-val mono ${optimization.guaranteed_min_profit > 0 ? 'positive' : ''}`}>
              ${optimization.guaranteed_min_profit.toFixed(2)}
            </div>
          </div>
          <div className="metric-box">
            <div className="metric-label">Net ROI</div>
            <div className={`metric-val mono ${optimization.roi_pct > 0 ? 'positive' : ''}`}>
              {optimization.roi_pct.toFixed(2)}%
            </div>
          </div>
          <div className="metric-box">
            <div className="metric-label">Feasible States</div>
            <div className="metric-val mono">
              {optimization.feasible_state_count}
              <span style={{ fontSize: 12, color: 'var(--text-muted)', fontWeight: 400 }}>
                /{optimization.feasible_state_count + optimization.eliminated_state_count}
              </span>
            </div>
          </div>
          <div className="metric-box">
            <div className="metric-label">Lock Horizon</div>
            <div className="metric-val mono" style={{ fontSize: 15 }}>
              {optimization.capital_lock_days ? `${optimization.capital_lock_days}d` : '—'}
              {optimization.annualized_roi_pct != null && optimization.annualized_roi_pct > 0 && (
                <span style={{ display: 'block', fontSize: 10.5, color: 'var(--text-muted)' }}>
                  ~{optimization.annualized_roi_pct.toFixed(1)}% ann.
                </span>
              )}
            </div>
          </div>
        </div>

        <div className={calloutClass}>
          <div style={{ fontWeight: 600, marginBottom: 4 }}>{authority.reason}</div>
          {optimization.unverified_headline_profit != null && optimization.unverified_headline_profit > 0 && (
            <div className="mono" style={{ fontSize: 12, marginTop: 6 }}>
              Unverified Headline Profit: <strong>+${optimization.unverified_headline_profit.toFixed(2)}</strong> →
              Re-solved after deleting broken edge: <strong>$0.00</strong>
            </div>
          )}
        </div>

        {authority.decision === 'HUMAN_APPROVAL' && onApprove && onReject && (
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 14 }}>
            <button
              id="btn-approve-trade"
              className="btn btn-primary"
              onClick={() => onApprove(cluster.cluster_id)}
            >
              <CheckCircle2 size={14} /> Approve Paper Execution
            </button>
            <button
              id="btn-reject-trade"
              className="btn btn-danger"
              onClick={() => onReject(cluster.cluster_id)}
            >
              <XCircle size={14} /> Reject Trade
            </button>
            {actionMsg && (
              <span className="mono" style={{ fontSize: 11.5, color: '#34d399' }}>
                {actionMsg}
              </span>
            )}
          </div>
        )}

        <div className="section-label">Adversarial Red-Team Verifier</div>
        <div className="callout" style={{ marginBottom: 12 }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 6 }}>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontWeight: 600 }}>
              {verification.ambiguity === 'CLEAR' ? (
                <ShieldCheck size={14} color="#10b981" />
              ) : (
                <ShieldAlert size={14} color={verification.ambiguity === 'AMBIGUOUS' ? '#f59e0b' : '#ef4444'} />
              )}
              Ambiguity Status: {verification.ambiguity}
            </span>
            <span className="mono" style={{ fontSize: 11, color: 'var(--text-muted)' }}>
              {proof_certificate.certificate_hash}
            </span>
          </div>
          <div style={{ color: 'var(--text-secondary)', fontSize: 12 }}>{verification.verifier_notes}</div>
          {verification.counterexample && (
            <div
              style={{
                marginTop: 8,
                padding: '8px 10px',
                borderRadius: 4,
                background: 'rgba(239,68,68,0.1)',
                color: '#fca5a5',
                fontSize: 12,
              }}
            >
              <strong>Counterexample:</strong> {verification.counterexample}
            </div>
          )}
        </div>

        <div className="section-label">Optimal Per-Level LP Order Legs (Budget ${optimization.budget.toFixed(2)})</div>
        {optimization.legs.length === 0 ? (
          <div style={{ fontSize: 12, color: 'var(--text-muted)', marginBottom: 12 }}>
            x* = 0 (No strictly positive worst-case arbitrage portfolio under verified constraints).
          </div>
        ) : (
          <table className="data-table" style={{ marginBottom: 12 }}>
            <thead>
              <tr>
                <th>Leg</th>
                <th>Level</th>
                <th>Ask → Eff.</th>
                <th>Shares</th>
                <th>Cost</th>
              </tr>
            </thead>
            <tbody>
              {optimization.legs.map((leg, i) => (
                <tr key={i}>
                  <td className="mono" style={{ fontWeight: 600 }}>
                    {leg.side} {leg.market_id}
                  </td>
                  <td className="mono">L{leg.level_index}</td>
                  <td className="mono">
                    {Math.round(leg.price * 100)}¢ → {Math.round(leg.effective_price * 100)}¢
                  </td>
                  <td className="mono">
                    {leg.shares.toFixed(2)}
                    {leg.liquidity_capped && (
                      <span className="badge badge-human" style={{ marginLeft: 6, fontSize: 10 }}>
                        CAPPED
                      </span>
                    )}
                  </td>
                  <td className="mono">${leg.cost.toFixed(2)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}

        <div className="section-label">Z3 World-State Payoff Matrix</div>
        <div style={{ maxHeight: 205, overflowY: 'auto', border: '1px solid var(--border-subtle)', borderRadius: 6 }}>
          <table className="data-table">
            <thead>
              <tr>
                {marketIds.map((mid) => (
                  <th key={mid}>{mid.toUpperCase()}</th>
                ))}
                <th>Status</th>
                <th>Payout</th>
                <th>Net Profit</th>
              </tr>
            </thead>
            <tbody>
              {optimization.world_states.slice(0, 16).map((ws, idx) => (
                <tr key={idx} className={!ws.feasible ? 'row-impossible' : ''}>
                  {marketIds.map((mid) => (
                    <td key={mid} className="mono">
                      {ws.state[mid] ? 'T' : 'F'}
                    </td>
                  ))}
                  <td>
                    {ws.feasible ? (
                      <span className="badge badge-auto" style={{ fontSize: 10 }}>
                        FEASIBLE
                      </span>
                    ) : (
                      <span className="badge badge-reject" style={{ fontSize: 10 }}>
                        IMPOSSIBLE
                      </span>
                    )}
                  </td>
                  <td className="mono">{ws.feasible ? `$${ws.payout.toFixed(2)}` : '—'}</td>
                  <td
                    className="mono"
                    style={{
                      fontWeight: 600,
                      color: ws.feasible && (ws.net_profit ?? 0) > 0 ? '#34d399' : 'var(--text-muted)',
                    }}
                  >
                    {ws.feasible && ws.net_profit != null ? `+$${ws.net_profit.toFixed(2)}` : 'Eliminated'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <div className="section-label">Machine-Verifiable Proof Certificate</div>
        <pre className="code-block">{JSON.stringify(proof_certificate, null, 2)}</pre>
      </div>
    </div>
  );
}
