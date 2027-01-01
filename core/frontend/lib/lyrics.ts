import { key, type Track } from "./api";

export const lyricsKey = (user: string, track: Track) =>
  "dmu:text:" + user + ":" + key(track);

export function parseLyrics(text: string) {
  return text.split(/\r?\n/).map((line) => {
    const m = line.match(/^\[(\d+):(\d+(?:\.\d+)?)\](.*)$/);
    return {
      pos: m ? Number(m[1]) * 60 + Number(m[2]) : -1,
      line: m ? m[3] : line,
    };
  });
}
export function activeLine(
  lines: ReturnType<typeof parseLyrics>,
  position: number,
) {
  return lines.findLastIndex((l) => l.pos >= 0 && l.pos <= position);
}
