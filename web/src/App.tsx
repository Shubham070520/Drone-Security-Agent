import { useEffect, useState } from "react";

type Health = { status: string; version: string; llm: "enabled" | "disabled" };

// Phase 0 shell: shows backend status. Dashboard views arrive in Phase 6.
export default function App() {
  const [health, setHealth] = useState<Health | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetch("/healthz")
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
      .then(setHealth)
      .catch((e: Error) => setError(e.message));
  }, []);

  return (
    <main style={{ fontFamily: "system-ui, sans-serif", padding: "2rem", maxWidth: 720 }}>
      <h1>Drone Security Analyst Agent</h1>
      {error && <p>Backend unreachable: {error}</p>}
      {!error && !health && <p>Checking backend…</p>}
      {health && (
        <p>
          Backend {health.status} · v{health.version} · agent{" "}
          {health.llm === "enabled" ? "online" : "offline (rule-based alerts only)"}
        </p>
      )}
    </main>
  );
}
