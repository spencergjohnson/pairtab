import type { Browser } from "../api";
import BrowserTile from "./BrowserTile";

export default function BrowserGrid({ browsers }: { browsers: Browser[] }) {
  return (
    <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 gap-4">
      {[...browsers]
        .sort((a, b) => a.id - b.id)
        .map((b) => <BrowserTile key={b.id} browser={b} />)}
    </div>
  );
}
