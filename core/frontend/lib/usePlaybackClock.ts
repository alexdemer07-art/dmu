import { useEffect, useReducer } from "react";
import type { Player } from "./player";

export function usePlaybackClock(player: Player) {
  const [, refresh] = useReducer((v) => v + 1, 0);
  const audio = player.output;
  useEffect(() => {
    if (!audio) return;
    audio.addEventListener("timeupdate", refresh);
    audio.addEventListener("durationchange", refresh);
    return () => {
      audio.removeEventListener("timeupdate", refresh);
      audio.removeEventListener("durationchange", refresh);
    };
  }, [audio]);
  return { position: player.position, duration: player.duration, refresh };
}
