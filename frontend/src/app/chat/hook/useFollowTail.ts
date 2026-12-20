import { useEffect, useLayoutEffect, useRef, type RefObject } from "react";

import { followAfterScroll, isUpwardWheel } from "../scroll-follow";

/**
 * Keeps an inner scroll box (a code block that is still being written) at
 * its own bottom while `version` changes, the same rule the transcript
 * follows: it pins before paint while the reader is at the end, and any
 * upward scroll or wheel inside the box detaches until they return there.
 */
export function useFollowTail(
  boxRef: RefObject<HTMLElement | null>,
  version: unknown,
): void {
  const followingRef = useRef(true);

  useLayoutEffect(() => {
    const box = boxRef.current;
    if (box !== null && followingRef.current) {
      // An instant jump, never a smooth scroll, so reduced motion is respected.
      box.scrollTop = box.scrollHeight;
    }
  }, [boxRef, version]);

  useEffect(() => {
    const box = boxRef.current;
    if (box === null) {
      return;
    }
    let lastTop = box.scrollTop;
    const handleScroll = () => {
      followingRef.current = followAfterScroll(followingRef.current, box, lastTop);
      lastTop = box.scrollTop;
    };
    const handleWheel = (event: WheelEvent) => {
      // A box that cannot scroll yet passes the wheel on to the transcript.
      if (isUpwardWheel(event.deltaY) && box.scrollHeight > box.clientHeight) {
        followingRef.current = false;
      }
    };
    box.addEventListener("scroll", handleScroll, { passive: true });
    box.addEventListener("wheel", handleWheel, { passive: true });
    return () => {
      box.removeEventListener("scroll", handleScroll);
      box.removeEventListener("wheel", handleWheel);
    };
  }, [boxRef]);
}
