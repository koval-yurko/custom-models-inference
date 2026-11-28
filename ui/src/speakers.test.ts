import { describe, expect, it } from "vitest";
import { NEW_RUN, runBody } from "./panels/stt/History";
import { byName, floatToPcm16, libNames, mixDown, namesBody, rangeLabel, sampleRange, withLibNames, type LibSpeaker, type Version } from "./panels/stt/lib";

const lib: LibSpeaker[] = [{ id: "a1", name: "Alice", created: "", samples: [] }];
const version = (labels: string[], names = {}) =>
  ({ names, response: { steps: [{ content: [{ annotations: labels.map((speaker) => ({ type: "word_info", text: "x", speaker, start_offset: "0s", end_offset: "1s" })) }] }] } }) as unknown as Version;

describe("speaker library", () => {
  it("names known labels from the library, and a deleted speaker", () => {
    expect(libNames(lib, ["known:a1", "known:gone", "spk_1"])).toEqual({ "known:a1": "Alice", "known:gone": "deleted speaker" });
    const v = withLibNames(version(["known:a1", "spk_1"], { spk_1: "Bob" }), lib);
    expect(v.names).toEqual({ "known:a1": "Alice", spk_1: "Bob" });
    const plain = version(["spk_1"]);
    expect(withLibNames(plain, lib)).toBe(plain);
  });
  it("saves only spk_<n> names", () => {
    expect(namesBody({ "known:a1": "Alice", spk_2: " Bob ", spk_3: "" })).toEqual({ spk_2: "Bob" });
  });
  it("cuts a sample to 30 s", () => {
    expect(sampleRange(10, 20)).toEqual([10, 20]);
    expect(sampleRange(10, 100)).toEqual([10, 40]);
  });
  it("makes 16-bit mono PCM", () => {
    const pcm = new DataView(floatToPcm16(new Float32Array([0, 1, -1, 2])).buffer);
    expect([0, 1, 2, 3].map((i) => pcm.getInt16(i * 2, true))).toEqual([0, 32767, -32767, 32767]);
    expect([...mixDown([new Float32Array([1, 0]), new Float32Array([0, 1])])]).toEqual([0.5, 0.5]);
  });
  it("puts the library choice into the run body", () => {
    expect(runBody(NEW_RUN)).toEqual({ diarization: true, speakers: true });
    expect(runBody({ ...NEW_RUN, speakerIds: ["a1"], numSpeakers: 3, lang: "en" })).toEqual({ language_codes: ["en"], diarization: true, speakers: ["a1"], num_speakers: 3 });
    expect(runBody({ ...NEW_RUN, useLibrary: false })).toEqual({ diarization: true, speakers: false });
    expect(runBody({ ...NEW_RUN, diarize: false, numSpeakers: 3 })).toEqual({ diarization: false });
  });

  it("finds a library speaker by name, so a retried save reuses it", () => {
    const lib = [{ id: "a1", name: "Alice", created: "", samples: [] }] as LibSpeaker[];
    expect(byName(lib, "  alice ")?.id).toBe("a1");
    expect(byName(lib, "Bob")).toBeUndefined();
    expect(byName(lib, " ")).toBeUndefined();
  });

  it("rounds the end of a sample range in the library, so 0 to 4.9 s does not show 00:00:04", () => {
    expect(rangeLabel(0, 4.9)).toBe("00:00:00 – 00:00:05");
    expect(rangeLabel(112.4, 134.2)).toBe("00:01:52 – 00:02:14");
  });
});
