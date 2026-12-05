import { useEffect } from 'react';
import { ArrowRight, Ban, Hand, ShieldCheck, Zap } from 'lucide-react';
import './story.css';

interface StoryProps {
  onOpenDesk: () => void;
}

const STEPS = [
  {
    title: 'Reads the rules and the book',
    body: 'Full resolution text from Polymarket Gamma, every ask level from the order book, and each market’s own taker fee schedule.',
  },
  {
    title: 'Finds the relations',
    body: 'Gemini proposes how markets relate: one implies another, two cannot both happen, two mean the same thing.',
  },
  {
    title: 'Catches the easy mistakes',
    body: 'A deterministic guardrail runs first. A later deadline can never imply an earlier one, whatever the model says.',
  },
  {
    title: 'Tries to break every edge',
    body: 'An adversarial verifier hunts for a concrete world where the claimed relation fails: another oracle, another timezone, a cancellation clause.',
  },
  {
    title: 'Proves the possible worlds',
    body: 'Z3 checks the graph is consistent and lists every world that can actually happen. Impossible combinations are removed.',
  },
  {
    title: 'Prices it, decides, writes it down',
    body: 'An exact per-level linear program with the official fee formula finds the worst-case profit. The gate acts, asks or refuses. A SHA-256 chained ledger records it.',
  },
];

const NEXT = [
  {
    title: 'Cross-event discovery',
    body: 'Find relations between markets on different event pages with general retrieval, not a hand-picked cluster.',
  },
  {
    title: 'Longer order-book record',
    body: 'Log best bid, best ask and depth over many hours, so “does the book actually cross, and for how long” has an answer.',
  },
  {
    title: 'A bigger labelled set',
    body: 'More human-labelled pairs beyond deadline nesting, with more rule traps, so precision and recall mean something.',
  },
  {
    title: 'Broker execution',
    body: 'Route approved trades to a paper, then live, account. The signing limits stay the same.',
  },
];

function Mark() {
  return (
    <svg width="26" height="26" viewBox="0 0 26 26" aria-hidden="true">
      <circle cx="13" cy="13" r="11.5" fill="#fff" stroke="#0d1625" strokeWidth="1.5" />
      <path d="M13 13 L24.5 13 A11.5 11.5 0 0 1 13 24.5 Z" fill="#edf0fd" />
      <line x1="13" y1="13" x2="13" y2="6" stroke="#2f4fe0" strokeWidth="1.8" strokeLinecap="round" />
      <line x1="13" y1="13" x2="19" y2="16" stroke="#0d1625" strokeWidth="1.8" strokeLinecap="round" />
      <circle cx="13" cy="13" r="1.6" fill="#0d1625" />
    </svg>
  );
}

export default function Story({ onOpenDesk }: StoryProps) {
  useEffect(() => {
    document.documentElement.dataset.view = 'story';
    window.scrollTo(0, 0);
    return () => {
      delete document.documentElement.dataset.view;
    };
  }, []);

  return (
    <div className="story">
      <header className="story-nav">
        <a className="story-brand" href="#/" aria-label="LogicArb overview">
          <Mark />
          <span>LogicArb</span>
        </a>
        <nav className="story-links" aria-label="Sections">
          <a href="#why">Why it matters</a>
          <a href="#how">How it decides</a>
          <a href="#limits">What we have not proven</a>
          <a href="#next">What’s next</a>
        </nav>
        <button id="story-open-desk-nav" className="story-btn story-btn-small" onClick={onOpenDesk}>
          Open the desk <ArrowRight size={14} />
        </button>
      </header>

      <main>
        <section className="story-hero">
          <p className="story-eyebrow">A proof-carrying agent for prediction markets</p>
          <h1>Find where markets contradict themselves. Prove it before you act.</h1>
          <p className="story-lede">
            Prediction markets price events one at a time and often overlook how they relate. LogicArb asks AI to
            find those relationships, tries hard to break them, and only then does the math. Every decision carries a
            rule, a proof and a record.
          </p>
          <div className="story-cta-row">
            <button id="story-open-desk-hero" className="story-btn" onClick={onOpenDesk}>
              Open the desk <ArrowRight size={16} />
            </button>
            <a className="story-link" href="#why">
              Read the story
            </a>
          </div>
          <p className="story-note">Paper trading only. No real orders are ever placed.</p>
        </section>

        <section id="why" className="story-section">
          <p className="story-kicker">Why this matters</p>
          <div className="story-stats">
            <div>
              <strong>6</strong>
              <span>steps on every run, in the same order</span>
            </div>
            <div>
              <strong>4</strong>
              <span>possible outcomes: act, ask, refuse, or no trade</span>
            </div>
            <div>
              <strong>0</strong>
              <span>real-money orders. Everything is paper</span>
            </div>
          </div>
        </section>

        <section className="story-section story-split">
          <div>
            <p className="story-kicker">The problem</p>
            <h2>A confident model is not a trustworthy one.</h2>
          </div>
          <div className="story-prose">
            <p>
              “Fed cuts by at least 50bp” can never be more likely than “Fed cuts by at least 25bp”. When the prices
              say otherwise, there may be a real gap. Or the two contracts may be worded differently, and the gap is a
              trap.
            </p>
            <p>
              Software can already read rules and spot patterns. What it cannot do is tell you which case you are in,
              or show why. <strong>What is missing is proof.</strong>
            </p>
            <p>
              We do not ask AI to predict the future. We ask it to say when the market disagrees with itself, then we
              make it defend the claim.
            </p>
          </div>
        </section>

        <section className="story-section">
          <p className="story-kicker">Who decides what</p>
          <h2>Signing limits for an agent.</h2>
          <div className="story-tiers">
            <article className="story-tier story-tier-act">
              <Zap size={20} />
              <h3>Acts on its own</h3>
              <p>
                Only when the rules are verified clear, the worst-case profit is positive after fees, at most two legs
                are involved, and the order book has the depth.
              </p>
            </article>
            <article className="story-tier story-tier-ask">
              <Hand size={20} />
              <h3>Asks a human</h3>
              <p>
                Three or more legs, depth that caps the size, or wording that is ambiguous. It arrives with the proof
                attached and waits for approval.
              </p>
            </article>
            <article className="story-tier story-tier-stop">
              <Ban size={20} />
              <h3>Refuses</h3>
              <p>
                The verifier finds a counterexample, the logic contradicts itself, or after fees and depth the profit
                is zero. Most of the time, the right answer is no trade.
              </p>
            </article>
          </div>
        </section>

        <section id="how" className="story-section">
          <p className="story-kicker">What happens when it runs</p>
          <h2>Six steps, every time.</h2>
          <ol className="story-steps">
            {STEPS.map((s, i) => (
              <li key={s.title}>
                <span className="story-step-n">{i + 1}</span>
                <div>
                  <h3>{s.title}</h3>
                  <p>{s.body}</p>
                </div>
              </li>
            ))}
          </ol>
        </section>

        <section className="story-section">
          <p className="story-kicker">A trap it caught</p>
          <div className="story-case">
            <div>
              <h2>“Announced” is not “completed”.</h2>
              <p>
                Two markets: <em>MegaCorp announces the acquisition by Dec 31</em> and{' '}
                <em>MegaCorp completes it by Dec 31</em>. Read naively, announcing implies completing, and the prices
                leave a gap of about $16 on $100.
              </p>
              <p>
                The verifier builds the world where it fails: announced, but regulators delay closing into next year.
                The edge is deleted, the program is solved again, and the guaranteed profit falls to <strong>$0.00</strong>.
                Decision: refuse.
              </p>
              <p className="story-fine">A curated scenario, not a live trade.</p>
            </div>
            <dl className="story-ledger">
              <div>
                <dt>Claimed edge</dt>
                <dd>announced ⇒ completed</dd>
              </div>
              <div>
                <dt>Counterexample</dt>
                <dd>announced = true, completed = false</dd>
              </div>
              <div>
                <dt>Worst-case profit</dt>
                <dd>about $16 → $0.00</dd>
              </div>
              <div>
                <dt>Decision</dt>
                <dd>REJECTED</dd>
              </div>
            </dl>
          </div>
        </section>

        <section className="story-section">
          <p className="story-kicker">Built on</p>
          <div className="story-built">
            <div>
              <strong>Polymarket</strong>
              <span>Gamma for rules and metadata, CLOB for every ask level.</span>
            </div>
            <div>
              <strong>Gemini</strong>
              <span>Relation discovery and the adversarial rule check.</span>
            </div>
            <div>
              <strong>Z3</strong>
              <span>Consistency and the list of worlds that can happen.</span>
            </div>
            <div>
              <strong>SciPy</strong>
              <span>Exact per-level linear program for worst-case profit.</span>
            </div>
          </div>
        </section>

        <section id="limits" className="story-section story-limits">
          <p className="story-kicker">What we have not proven</p>
          <h2>We would rather say it than have you find it.</h2>
          <ul>
            <li>
              Most live clusters are priced consistently. The usual answer is no trade, and we have not shown a
              repeatable, executable opportunity on live markets.
            </li>
            <li>
              The headline demos and the ablation use curated scenarios. The Evidence view says which numbers are which.
            </li>
            <li>
              Relation discovery is scored against a small human-labelled set, and it has misses. The desk shows the
              current score.
            </li>
            <li>
              A “guaranteed” profit holds only if the verified relations hold and every leg fills. Real execution adds
              leg risk and latency.
            </li>
          </ul>
        </section>

        <section id="next" className="story-section">
          <p className="story-kicker">What’s next</p>
          <h2>The signing model stays. What it can touch grows.</h2>
          <div className="story-next">
            {NEXT.map((n, i) => (
              <article key={n.title}>
                <span>{String(i + 1).padStart(2, '0')}</span>
                <h3>{n.title}</h3>
                <p>{n.body}</p>
              </article>
            ))}
          </div>
        </section>

        <section className="story-final">
          <ShieldCheck size={28} />
          <h2>Confident enough to act. Careful enough to say no.</h2>
          <button id="story-open-desk-final" className="story-btn story-btn-light" onClick={onOpenDesk}>
            Open the desk <ArrowRight size={16} />
          </button>
        </section>
      </main>

      <footer className="story-footer">
        An experimental hackathon prototype. Paper trading only. Not financial or investment advice.
      </footer>
    </div>
  );
}
