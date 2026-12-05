import { useEffect, useState } from 'react';
import { RefreshCw, ShieldAlert, Sliders } from 'lucide-react';
import type { OpportunityCluster } from '../types';
import { ProofPanel } from './ProofPanel';

export function InteractiveCalculator() {
  const [aYes, setAYes] = useState(0.4);
  const [bNo, setBNo] = useState(0.45);
  const [depth, setDepth] = useState(200);
  const [feeRate, setFeeRate] = useState(0.05);
  const [budget, setBudget] = useState(100);
  const [multiLeg, setMultiLeg] = useState(false);
  const [rulesA, setRulesA] = useState(
    'Resolves YES ONLY if the scheduled Dec 18 FOMC meeting statement lowers the federal funds rate by >= 25bps.'
  );
  const [rulesB, setRulesB] = useState(
    'Resolves YES ONLY if the scheduled Dec 18 FOMC meeting statement lowers the federal funds rate by >= 50bps.'
  );
  const [result, setResult] = useState<OpportunityCluster | null>(null);
  const [verifying, setVerifying] = useState(false);

  const runCalc = async (withLlmVerifier: boolean) => {
    if (withLlmVerifier) setVerifying(true);
    try {
      const resp = await fetch('/api/calculator', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          market_a_question: 'Fed cuts rates by >= 25bps in Dec?',
          market_b_question: 'Fed cuts rates by >= 50bps in Dec?',
          market_a_yes_ask: aYes,
          market_a_no_ask: Number((1 - aYes + 0.02).toFixed(2)),
          market_b_yes_ask: Number((1 - bNo + 0.01).toFixed(2)),
          market_b_no_ask: bNo,
          market_a_liquidity: depth,
          market_b_liquidity: depth,
          relation: 'IMPLIES',
          source_is_b: true,
          fee_rate: feeRate,
          budget,
          simulated_multi_leg_flag: multiLeg,
          rules_a: rulesA,
          rules_b: rulesB,
          run_llm_verifier: withLlmVerifier,
        }),
      });
      if (resp.ok) {
        setResult(await resp.json());
      }
    } finally {
      if (withLlmVerifier) setVerifying(false);
    }
  };

  useEffect(() => {
    const timer = setTimeout(() => {
      void runCalc(false);
    }, 120);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [aYes, bNo, depth, feeRate, budget, multiLeg]);

  const injectRuleTrap = () => {
    setRulesB(
      'Resolves YES if cumulative cuts in December total >= 50bps, INCLUDING any unscheduled inter-meeting emergency rate cut.'
    );
  };

  const resetDefaults = () => {
    setAYes(0.4);
    setBNo(0.45);
    setDepth(200);
    setFeeRate(0.05);
    setBudget(100);
    setMultiLeg(false);
    setRulesA('Resolves YES ONLY if the scheduled Dec 18 FOMC meeting statement lowers the federal funds rate by >= 25bps.');
    setRulesB('Resolves YES ONLY if the scheduled Dec 18 FOMC meeting statement lowers the federal funds rate by >= 50bps.');
  };

  const fixedSpread = result?.optimization.fixed_unit_spread_profit;

  return (
    <div className="calc-grid">
      <div className="panel">
        <div className="panel-header">
          <div className="panel-title">
            <Sliders size={14} />
            Stress-Test Sandbox (B ⇒ A)
          </div>
          <button id="btn-calc-reset" className="btn" onClick={resetDefaults} style={{ padding: '4px 9px', fontSize: 11.5 }}>
            <RefreshCw size={12} /> Reset
          </button>
        </div>

        <div className="panel-body">
          <div className="control-group">
            <div className="control-header">
              <span>Market A (≥25bp) YES Ask</span>
              <strong className="mono">{Math.round(aYes * 100)}¢</strong>
            </div>
            <input
              id="slider-a-yes"
              type="range"
              min="0.15"
              max="0.80"
              step="0.01"
              value={aYes}
              onChange={(e) => setAYes(parseFloat(e.target.value))}
            />
          </div>

          <div className="control-group">
            <div className="control-header">
              <span>Market B (≥50bp) NO Ask</span>
              <strong className="mono">{Math.round(bNo * 100)}¢</strong>
            </div>
            <input
              id="slider-b-no"
              type="range"
              min="0.15"
              max="0.80"
              step="0.01"
              value={bNo}
              onChange={(e) => setBNo(parseFloat(e.target.value))}
            />
          </div>

          <div className="control-group">
            <div className="control-header">
              <span>Available CLOB Depth (shares)</span>
              <strong className="mono">{depth} shares</strong>
            </div>
            <input
              id="slider-depth"
              type="range"
              min="20"
              max="500"
              step="10"
              value={depth}
              onChange={(e) => setDepth(parseFloat(e.target.value))}
            />
          </div>

          <div className="control-group">
            <div className="control-header">
              <span>Polymarket Taker Fee Rate (rate × p(1−p))</span>
              <strong className="mono">{(feeRate * 100).toFixed(0)}%</strong>
            </div>
            <input
              id="slider-fee"
              type="range"
              min="0"
              max="0.05"
              step="0.01"
              value={feeRate}
              onChange={(e) => setFeeRate(parseFloat(e.target.value))}
            />
            <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
              {[
                { label: '0% Geopolitics', val: 0.0 },
                { label: '1% Econ/Crypto', val: 0.01 },
                { label: '5% Finance/Tech', val: 0.05 },
              ].map((tier) => (
                <button
                  key={tier.label}
                  className={`btn ${feeRate === tier.val ? 'btn-primary' : ''}`}
                  onClick={() => setFeeRate(tier.val)}
                  style={{ padding: '3px 7px', fontSize: 10.5, flex: 1, justifyContent: 'center' }}
                >
                  {tier.label}
                </button>
              ))}
            </div>
          </div>

          <div className="control-group">
            <div className="control-header">
              <span>Capital Budget (USD)</span>
              <strong className="mono">${budget}</strong>
            </div>
            <input
              id="slider-budget"
              type="range"
              min="50"
              max="500"
              step="25"
              value={budget}
              onChange={(e) => setBudget(parseFloat(e.target.value))}
            />
          </div>

          <div className="toggle-row">
            <span>Simulate 3+ Legs (Leg-Risk Escalation)</span>
            <input
              id="toggle-multileg"
              type="checkbox"
              checked={multiLeg}
              onChange={(e) => setMultiLeg(e.target.checked)}
            />
          </div>

          <div className="callout" style={{ marginTop: 10 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4 }}>
              <span style={{ color: 'var(--text-secondary)' }}>Fixed 1-Unit Spread (can be &lt; 0):</span>
              <strong
                className="mono"
                style={{ color: (fixedSpread ?? 0) >= 0 ? '#34d399' : '#f87171' }}
              >
                {fixedSpread != null ? `${fixedSpread >= 0 ? '+' : ''}$${fixedSpread.toFixed(2)}` : '—'}
              </strong>
            </div>
            <div style={{ display: 'flex', justifyContent: 'space-between' }}>
              <span style={{ color: 'var(--text-secondary)' }}>LP Optimum t* (always ≥ 0):</span>
              <strong className="mono" style={{ color: '#34d399' }}>
                ${(result?.optimization.guaranteed_min_profit ?? 0).toFixed(2)}
              </strong>
            </div>
          </div>

          <div className="section-label">Live Gemini Red-Team Rule Tampering</div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            <textarea
              id="input-rules-a"
              className="rule-input"
              value={rulesA}
              onChange={(e) => setRulesA(e.target.value)}
            />
            <textarea
              id="input-rules-b"
              className="rule-input"
              value={rulesB}
              onChange={(e) => setRulesB(e.target.value)}
            />
            <div style={{ display: 'flex', gap: 8 }}>
              <button id="btn-inject-trap" className="btn btn-amber" onClick={injectRuleTrap} style={{ flex: 1 }}>
                Inject Emergency-Cut Trap
              </button>
              <button
                id="btn-run-redteam"
                className="btn btn-danger"
                disabled={verifying}
                onClick={() => void runCalc(true)}
                style={{ flex: 1 }}
              >
                <ShieldAlert size={13} />
                {verifying ? 'Verifying…' : 'Run Live Red-Team'}
              </button>
            </div>
          </div>
        </div>
      </div>

      <div>
        {result ? (
          <ProofPanel cluster={result} />
        ) : (
          <div className="panel">
            <div className="panel-body" style={{ color: 'var(--text-muted)' }}>
              Solving LP…
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
