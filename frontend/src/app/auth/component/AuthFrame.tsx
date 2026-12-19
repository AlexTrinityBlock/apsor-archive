import { useEffect, useRef, useState, type ReactNode } from "react";

import { BrandMark } from "../../component/BrandMark";
import { useI18n } from "../../i18n";
import "../auth.css";

interface AuthFrameProps {
  readonly title: string;
  readonly description?: string;
  readonly children: ReactNode;
  readonly footer?: ReactNode;
}

/**
 * The public threshold of the archive: a full-bleed library cover and one
 * parchment card holding the wordmark and form. It deliberately sits outside
 * AppShell so no navigation leaks before sign-in.
 */
export function AuthFrame({ title, description, children, footer }: AuthFrameProps) {
  const { t } = useI18n();
  const coverRef = useRef<HTMLImageElement>(null);
  const [loaded, setLoaded] = useState(false);

  // A cached image can finish before React attaches onLoad.
  useEffect(() => {
    if (coverRef.current?.complete) setLoaded(true);
  }, []);

  return (
    <main className="auth-screen">
      <div className="auth-cover" aria-hidden="true">
        <img
          className="auth-cover__placeholder"
          src="/auth/library-cover-placeholder.avif"
          alt=""
          width={48}
          height={32}
        />
        <img
          ref={coverRef}
          className="auth-cover__image"
          data-loaded={loaded}
          src="/auth/library-cover.avif"
          srcSet="/auth/library-cover-768.avif 768w, /auth/library-cover.avif 1536w"
          sizes="100vw"
          alt=""
          width={1536}
          height={1024}
          decoding="async"
          fetchPriority="high"
          onLoad={() => setLoaded(true)}
        />
      </div>

      <section className="auth-card">
        <header className="auth-card__brand">
          <span className="brand-seal brand-seal--image auth-card__seal" aria-hidden="true">
            <BrandMark size={42} />
          </span>
          <h1>{t("core.app.name")}</h1>
        </header>
        <p className="auth-card__title">{title}</p>
        {description ? <p className="auth-card__description">{description}</p> : null}
        {children}
        {footer ? <div className="auth-card__footer">{footer}</div> : null}
      </section>
    </main>
  );
}
