import { Link } from "react-router-dom";
import { useFleet } from "../useFleet";
import BrowserGrid from "./BrowserGrid";
import PoolStats from "./PoolStats";

export default function Dashboard() {
  const { browsers, pool, error } = useFleet();

  return (
    <div className="px-6 py-5">
      <div className="flex items-center justify-between mb-5">
        <PoolStats stats={pool} />
        <Link to="/profiles" className="btn-ghost">
          Profiles
        </Link>
      </div>
      {error && <div className="banner-bad mb-4">{error}</div>}

      <section>
        <h2 className="section-title mb-3">Running</h2>
        {browsers.length === 0 ? (
          <div className="border border-border rounded px-3 py-4 text-xs text-slate-500">
            No browsers running.{" "}
            <Link to="/profiles" className="link-accent">
              Launch a profile
            </Link>
          </div>
        ) : (
          <BrowserGrid browsers={browsers} />
        )}
      </section>
    </div>
  );
}
