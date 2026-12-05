import { useEffect, useState } from 'react';
import { Activity, BarChart3, Layers, Radar, ShieldCheck, Sliders } from 'lucide-react';
import type { OpportunityCluster } from './types';
import { LogicGraph } from './components/LogicGraph';
import { ProofPanel } from './components/ProofPanel';
import { StreamingBoard } from './components/StreamingBoard';
import { InteractiveCalculator } from './components/InteractiveCalculator';
import { EvidenceView } from './components/EvidenceView';

type ActiveTab = 'terminal' | 'calculator' | 'evidence';

function decisionBadge(decision: string) {
  if (decision === 'AUTO_EXECUTE') return 'badge badge-auto';
  if (decision === 'HUMAN_APPROVAL') return 'badge badge-human';
  if (decision === 'REJECTED') return 'badge badge-reject';
  return 'badge badge-notrade';
}

export default function App() {
  const [tab, setTab] = useState<ActiveTab>('terminal');
  const [opportunities, setOpportunities] = useState<OpportunityCluster[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [scanning, setScanning] = useState(false);
  const [actionMsg, setActionMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [offline, setOffline] = useState(false);

  const loadOpportunities = async () => {
    try {
      const resp = await fetch('/api/opportunities');
      if (!resp.ok) throw new Error('Backend unreachable');
      const data = await resp.json();
      const list: OpportunityCluster[] = data.opportunities || [];
      setOpportunities(list);
      setErrorMsg(null);
      if (list.length > 0 && !selectedId) {
        setSelectedId(list[0].cluster_id);
      }
    } catch {
      setErrorMsg('Backend API offline on port 8000 — start uvicorn app.main:app --app-dir backend --port 8000');
    }
  };

  useEffect(() => {
    fetch('/api/health')
      .then((r) => r.json())
      .then((h) => setOffline(h.mode === 'offline_replay'))
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    void loadOpportunities();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleScanLive = async () => {
    setScanning(true);
    setErrorMsg(null);
    try {
      const resp = await fetch('/api/scan-live?max_events=2&budget=100', {
        method: 'POST',
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      await loadOpportunities();
      const refreshed = await (await fetch('/api/opportunities')).json();
      if (refreshed.opportunities?.length) {
        setSelectedId(refreshed.opportunities[0].cluster_id);
      }
    } catch (e) {
      setErrorMsg(`Live scan failed: ${String(e)}`);
    } finally {
      setScanning(false);
    }
  };

  const handleApprove = async (clusterId: string) => {
    const resp = await fetch(`/api/approve/${clusterId}`, { method: 'POST' });
    if (resp.ok) {
      const rec = await resp.json();
      setActionMsg(`Logged ${rec.trade_id} (${rec.decision})`);
    }
  };

  const handleReject = async (clusterId: string) => {
    const resp = await fetch(`/api/reject/${clusterId}`, { method: 'POST' });
    if (resp.ok) {
      const rec = await resp.json();
      setActionMsg(`Logged ${rec.trade_id} (${rec.decision})`);
    }
  };

  const selectedCluster =
    opportunities.find((o) => o.cluster_id === selectedId) || opportunities[0] || null;

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <div className="brand-mark">
            <ShieldCheck size={17} />
          </div>
          <div>
            <h1>LogicArb</h1>
            <div className="brand-sub">Proof-Carrying Financial Agent · Z3 + Per-Level LP + Red-Team Verifier</div>
          </div>
        </div>

        <nav className="nav-tabs" aria-label="Primary views">
          <button
            id="tab-terminal"
            className={`nav-tab ${tab === 'terminal' ? 'active' : ''}`}
            onClick={() => setTab('terminal')}
          >
            <Layers size={14} /> Arbitrage Terminal
          </button>
          <button
            id="tab-calculator"
            className={`nav-tab ${tab === 'calculator' ? 'active' : ''}`}
            onClick={() => setTab('calculator')}
          >
            <Sliders size={14} /> Interactive Sandbox
          </button>
          <button
            id="tab-evidence"
            className={`nav-tab ${tab === 'evidence' ? 'active' : ''}`}
            onClick={() => setTab('evidence')}
          >
            <BarChart3 size={14} /> Ablation &amp; Audit Ledger
          </button>
        </nav>

        <div className="topbar-actions">
          {offline && (
            <span id="badge-offline" className="badge badge-human" title="No network or Gemini needed; inputs come from backend/replay/">
              OFFLINE REPLAY
            </span>
          )}
          <a id="link-story" className="btn" href="#/" style={{ textDecoration: 'none' }}>
            The story
          </a>
          <button
            id="btn-scan-live"
            className="btn btn-primary"
            disabled={scanning}
            onClick={() => void handleScanLive()}
          >
            <Radar size={14} />
            {scanning ? (offline ? 'Loading recording…' : 'Scanning Live Polymarket…') : offline ? 'Load Recorded Scan' : 'Scan Live Polymarket'}
          </button>
        </div>
      </header>

      <main className="main-content">
        {errorMsg && <div className="callout callout-danger">{errorMsg}</div>}

        {tab === 'terminal' && (
          <>
            <div className="terminal-grid">
              {/* Left Column: Opportunity Feed */}
              <aside className="panel">
                <div className="panel-header">
                  <div className="panel-title">
                    <Activity size={14} />
                    Event Clusters ({opportunities.length})
                  </div>
                </div>
                <div className="opp-list">
                  {opportunities.map((opp) => (
                    <button
                      key={opp.cluster_id}
                      id={`opp-${opp.cluster_id}`}
                      className={`opp-item ${selectedCluster?.cluster_id === opp.cluster_id ? 'selected' : ''}`}
                      onClick={() => {
                        setSelectedId(opp.cluster_id);
                        setActionMsg(null);
                      }}
                    >
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
                        <span className={`badge ${opp.source === 'live' ? 'badge-live' : 'badge-notrade'}`}>
                          {opp.source === 'live' ? 'LIVE POLYMARKET' : opp.source === 'recorded' ? 'RECORDED POLYMARKET' : 'CURATED DEMO'}
                        </span>
                        <span className={decisionBadge(opp.authority.decision)}>
                          {opp.authority.decision}
                        </span>
                      </div>
                      <div className="opp-title">{opp.title}</div>
                      <div className="opp-meta mono">
                        <span>{opp.markets.length} markets</span>
                        <span style={{ color: opp.optimization.guaranteed_min_profit > 0 ? '#34d399' : 'var(--text-muted)' }}>
                          t* = ${opp.optimization.guaranteed_min_profit.toFixed(2)}
                        </span>
                      </div>
                    </button>
                  ))}
                </div>
              </aside>

              {/* Middle Column: Event Logic Graph & Orderbook */}
              <div>
                {selectedCluster ? (
                  <LogicGraph cluster={selectedCluster} />
                ) : (
                  <div className="panel">
                    <div className="panel-body" style={{ color: 'var(--text-muted)' }}>
                      Select a cluster to inspect its Event Knowledge Graph.
                    </div>
                  </div>
                )}
              </div>

              {/* Right Column: Proof Certificate, Verifier & World States */}
              <div>
                {selectedCluster && (
                  <ProofPanel
                    cluster={selectedCluster}
                    onApprove={(id) => void handleApprove(id)}
                    onReject={(id) => void handleReject(id)}
                    actionMsg={actionMsg}
                  />
                )}
              </div>
            </div>
          </>
        )}

        {tab === 'calculator' && <InteractiveCalculator />}

        {tab === 'evidence' && <EvidenceView />}

        {/* Persistent Live SSE Streaming Board */}
        <StreamingBoard />
      </main>
    </div>
  );
}
