"use client";

import Image from "next/image";
import { CircuitBoard } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { loadCircuitPreview } from "./circuit-preview-loader";

/** Shared lazy + concurrency-throttled SVG preview for circuit library cards. */
export function CircuitPreviewThumb({
  previewPath,
  alt,
  tag,
  imgClassName,
  placeholderClassName,
}: {
  previewPath: string;
  alt: string;
  tag: string;
  imgClassName: string;
  placeholderClassName: string;
}) {
  const hostRef = useRef<HTMLDivElement>(null);
  const [visible, setVisible] = useState(
    () => typeof IntersectionObserver === "undefined",
  );
  const [url, setUrl] = useState<string | null>(null);

  useEffect(() => {
    if (visible) return;
    const node = hostRef.current;
    if (!node || typeof IntersectionObserver === "undefined") {
      setVisible(true);
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          setVisible(true);
          observer.disconnect();
        }
      },
      { rootMargin: "160px" },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [visible]);

  useEffect(() => {
    if (!visible) return;
    let active = true;
    let objectUrl: string | null = null;
    const controller = new AbortController();
    setUrl(null);
    void loadCircuitPreview(previewPath, { tag, signal: controller.signal }).then(
      (blob) => {
        if (!active || !blob) return;
        objectUrl = URL.createObjectURL(blob);
        setUrl(objectUrl);
      },
    );
    return () => {
      active = false;
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [previewPath, tag, visible]);

  if (!url) {
    return (
      <div ref={hostRef} className={placeholderClassName}>
        <CircuitBoard size={26} aria-hidden="true" />
      </div>
    );
  }
  return (
    <Image
      className={imgClassName}
      src={url}
      alt={alt}
      width={320}
      height={180}
      unoptimized
    />
  );
}
