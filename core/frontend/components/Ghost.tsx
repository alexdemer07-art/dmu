type Mood = "dance" | "rest" | "welcome" | "offline";

// All poses use the same canvas and the same frame order as SearchGhost.kt.
const frames = [1, 2, 3, 4].map((n) => (
  <img
    key={n}
    src={"/ghost/dance_0" + n + ".png"}
    width="640"
    height="640"
    alt=""
    draggable={false}
  />
));

export function Ghost({ mood = "dance" }: { mood?: Mood }) {
  return (
    <span aria-hidden="true" className={"ghost ghost-" + mood}>
      {mood === "offline" ? (
        <svg viewBox="0 0 640 640">
          <image href="/ghost/dance_02.png" width="640" height="640" />
          <g fill="none" stroke="#111" strokeLinecap="round" strokeWidth="14">
            <path d="M197 218 Q228 211 246 189 M341 195 Q352 218 383 225" />
            <rect
              x="250"
              y="289"
              width="68"
              height="62"
              rx="8"
              fill="#949494"
              stroke="none"
            />
            <path d="M264 344 Q282 309 307 345" strokeWidth="17" />
          </g>
          <path fill="#aacffa" d="M366 307 Q333 347 364 351 Q391 349 366 307" />
        </svg>
      ) : mood === "welcome" ? (
        frames[0]
      ) : (
        <span className="ghostFrames">{frames}</span>
      )}
    </span>
  );
}

export function GhostStatus({ children }: { children: string }) {
  return (
    <div className="ghostStatus" role="status">
      <Ghost />
      {children}
    </div>
  );
}
