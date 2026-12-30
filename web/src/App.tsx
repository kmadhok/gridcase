import { href, useRoute } from "./router";
import { NowView } from "./views/NowView";
import { CaseView } from "./views/CaseView";
import { CatalogView } from "./views/CatalogView";
import { DigestView } from "./views/DigestView";
import { ExploreView } from "./views/ExploreView";

// Tabs: muted until current, then ink on a 2px accent underline.
const TAB = "whitespace-nowrap border-b-2 border-transparent py-2.5 transition-colors duration-150 hover:text-accent aria-[current=page]:border-accent aria-[current=page]:text-ink lg:py-3";

export default function App() {
  const route = useRoute();
  return (
    <div className="pb-16">
      {/* The site's bar (index.html) is the first row; this is the demo's own, quieter second row, stuck under it. */}
      <header className="relative z-30 border-b border-rule bg-paper/90 px-3 backdrop-blur-md md:px-8 lg:sticky lg:top-[64px]">
        <nav aria-label="MarketCase" className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-5 lg:h-12 lg:flex-nowrap">
          <a href={href({ view: "now" })} className="flex h-11 items-center whitespace-nowrap text-[15px] font-medium transition-colors duration-150 hover:text-accent lg:h-auto" data-testid="nav-now">MarketCase</a>
          <div className="flex min-w-0 basis-full flex-wrap items-center gap-x-5 text-sm text-ink-soft lg:ml-auto lg:basis-auto lg:flex-nowrap lg:gap-x-6">
            {route.view !== "now" && (
              <a href={href({ view: "now" })} className={TAB}>← Now</a>
            )}
            <a href={href({ view: "digest" })} aria-current={route.view === "digest" ? "page" : undefined} className={TAB} data-testid="nav-digest">Morning read</a>
            <a href={href({ view: "explore", query: "" })} aria-current={route.view === "explore" ? "page" : undefined} className={TAB} data-testid="nav-explore">Explore</a>
            <a href={href({ view: "kpis" })} aria-current={route.view === "kpis" ? "page" : undefined} className={TAB} data-testid="nav-kpis">What each number means</a>
          </div>
        </nav>
      </header>
      <div className="px-3 md:px-8">
        <p className="mx-auto mt-4 hidden max-w-6xl text-sm text-ink-muted md:block md:px-1">When a Polymarket number moves, MarketCase finds out why — and shows its work.</p>
        <main className="mx-auto mt-8 max-w-6xl md:mt-12">
          {route.view === "now" && <NowView />}
          {route.view === "case" && <CaseView id={route.id} />}
          {route.view === "kpis" && <CatalogView />}
          {route.view === "digest" && <DigestView day={route.day} />}
          {route.view === "explore" && <ExploreView key={route.query} query={route.query} />}
        </main>
      </div>
    </div>
  );
}
