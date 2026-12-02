/**
 * AU | UK | IE switch. Content for both regions is already in the HTML (see R.astro / Regional.astro);
 * this flips `data-region`, keeps `lang`, title and signup links in step, remembers the choice and
 * tells interactive widgets (`regionchange`). A region that doesn't match the page's own path loads
 * that region's page, so the canonical link and structured data always match (audit FRONT-05).
 */
export type Region = 'au' | 'uk' | 'ie';

const LANG: Record<Region, string> = { au: 'en-AU', uk: 'en-GB', ie: 'en-IE' };
const PATH: Record<Region, string> = { au: '/', uk: '/uk/', ie: '/ie/' };
const STATUS: Record<Region, string> = {
  au: 'Showing Australian prices and details',
  uk: 'Showing United Kingdom prices and details',
  ie: 'Showing Irish prices and details',
};

/** Button.astro's data-signup-<region> attributes, as dataset keys. */
const SIGNUP_KEY: Record<Region, string> = { au: 'signupAu', uk: 'signupUk', ie: 'signupIe' };

const asRegion = (v: string | undefined): Region => (v === 'uk' || v === 'ie' ? v : 'au');

export function currentRegion(): Region {
  return asRegion(document.documentElement.dataset.region);
}

function save(region: Region) {
  try {
    localStorage.setItem('region', region);
  } catch {
    /* storage blocked: the choice lasts for this page view only */
  }
}

function apply(region: Region, { announce }: { announce: boolean }) {
  const root = document.documentElement;
  root.dataset.region = region;
  root.lang = LANG[region];

  const key = SIGNUP_KEY[region];
  document.querySelectorAll<HTMLAnchorElement>('a[data-signup-au]').forEach((a) => {
    const href = a.dataset[key];
    if (href) a.href = href;
  });

  document.querySelectorAll<HTMLButtonElement>('[data-region-option]').forEach((btn) => {
    btn.setAttribute('aria-pressed', String(btn.dataset.regionOption === region));
  });

  const title = document.querySelector<HTMLMetaElement>(`meta[name="title-${region}"]`)?.content;
  if (title) document.title = title;

  // Audit FRONT-05: go to the regional page itself instead of rewriting the URL, so its canonical
  // link and structured data match what is shown. Once there the path matches, so no loop.
  const target = PATH[region] + location.search + location.hash;
  if (location.pathname !== PATH[region]) {
    if (announce) location.assign(target);      // the visitor chose: a normal navigation
    else location.replace(target);              // a saved preference on load: no extra history entry
    return;
  }

  if (announce) {
    const live = document.getElementById('region-status');
    if (live) live.textContent = STATUS[region];
  }
  document.dispatchEvent(new CustomEvent<Region>('regionchange', { detail: region }));
}

export function setRegion(region: Region) {
  save(region);
  apply(region, { announce: true });
}

export function initRegion() {
  document.querySelectorAll<HTMLButtonElement>('[data-region-option]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const r = asRegion(btn.dataset.regionOption);
      if (r !== currentRegion()) setRegion(r);
    });
  });
  // region-init.js may already have switched the page; bring links and URL in line.
  apply(currentRegion(), { announce: false });
}
