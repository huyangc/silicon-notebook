import { useId } from "react";

function slideArtwork(visualStyle: string, paintId: string) {
  switch (visualStyle) {
    case "blueprint":
      return <>
        <rect width="160" height="90" fill="#102b52" />
        <path d="M0 15H160M0 30H160M0 45H160M0 60H160M0 75H160M20 0V90M40 0V90M60 0V90M80 0V90M100 0V90M120 0V90M140 0V90" stroke="#2b517a" strokeWidth=".5" />
        <rect x="13" y="19" width="55" height="43" fill="#173965" stroke="#78cfed" />
        <path d="M19 29h34m-34 7h40m-40 10h29m-29 6h21" stroke="#b6eaff" strokeWidth="2" />
        <path d="m83 56 28 15 33-16-29-14Zm0-12 28 15 33-16-29-14Zm0-13 28 15 33-16-29-14Z" fill="#225586" stroke="#87ddfa" />
        <path d="M79 78h68m-68-3v6m68-6v6" stroke="#78cfed" strokeWidth=".7" />
      </>;
    case "swiss-minimal":
      return <>
        <rect width="160" height="90" fill="#fff" />
        <path d="M12 14h83v8H12zm0 12h58v6H12z" fill="#171719" />
        <text x="12" y="63" fill="#d72935" fontSize="27" fontWeight="800">01</text>
        <text x="58" y="63" fill="#224db4" fontSize="27" fontWeight="800">02</text>
        <text x="104" y="63" fill="#171719" fontSize="27" fontWeight="800">03</text>
        <path d="M12 68h136M52 40v39m46-39v39M12 75h27m19 0h26m20 0h28" stroke="#171719" strokeWidth=".7" />
      </>;
    case "data-journalism":
      return <>
        <rect width="160" height="90" fill="#f2f3f3" />
        <path d="M12 12h46v3H12zm0 10h91v6H12z" fill="#233039" />
        <path d="M12 18h136M12 39h70m-70 10h70M12 59h70M12 69h70M12 79h70m12-40h54m-54 10h54m-54 10h54m-54 10h54m-54 10h54" stroke="#a7b1b8" strokeWidth=".6" />
        <path d="M17 61h8v18h-8zm13-8h8v26h-8zm13 4h8v22h-8zm13-13h8v35h-8zm13-6h8v41h-8z" fill="#368a8e" />
        <path d="M96 44h26m-26 10h22m-22 10h25m-25 10h18m19-30h12m-12 10h8m-8 10h14m-14 10h10" stroke="#4d616d" strokeWidth="1.6" />
      </>;
    case "editorial":
      return <>
        <rect width="160" height="90" fill="#faf3e5" />
        <path d="M12 11h136m-136 31h136" stroke="#847463" strokeWidth=".6" />
        <text x="12" y="35" fill="#302520" fontFamily="serif" fontSize="21" fontWeight="700">观察与思考</text>
        <path d="M12 50h35m-35 6h37m-37 6h31m-31 6h37m-37 6h24m22-24h33m-33 6h36m-36 6h29m-29 6h36m-36 6h23" stroke="#796d5e" />
        <rect x="102" y="48" width="46" height="30" fill="#e8d8bd" />
        <text x="106" y="70" fill="#985442" fontFamily="Georgia, serif" fontSize="26">“</text>
        <path d="M119 59h23m-23 5h18m-18 5h20" stroke="#796053" />
      </>;
    case "dark-tech":
      return <>
        <rect width="160" height="90" fill="#121824" />
        <path d="M12 14h73v6H12zm0 11h45v2H12z" fill="#c9faff" />
        <rect x="12" y="36" width="75" height="42" rx="5" fill="#173345" stroke="#38d8ec" />
        <rect x="94" y="36" width="54" height="42" rx="5" fill="#1a2539" stroke="#375d84" />
        <text x="19" y="64" fill="#6af4fa" fontSize="22" fontWeight="700">98%</text>
        <path d="M20 71h33m47-2 11-10 9 5 10-17 11 4" fill="none" stroke="#4ee3ff" strokeWidth="1.5" />
      </>;
    case "soft-rounded":
      return <>
        <rect width="160" height="90" fill="#edf5ff" />
        <rect x="12" y="13" width="78" height="6" rx="3" fill="#405783" />
        <rect x="12" y="24" width="52" height="3" rx="1.5" fill="#94a7c8" />
        <rect x="12" y="36" width="42" height="42" rx="9" fill="#d9e6ff" />
        <rect x="59" y="36" width="42" height="42" rx="9" fill="#e4dcfa" />
        <rect x="106" y="36" width="42" height="42" rx="9" fill="#d5eee9" />
        <circle cx="24" cy="48" r="5" fill="#627fc8" />
        <circle cx="71" cy="48" r="5" fill="#8b6cb2" />
        <circle cx="118" cy="48" r="5" fill="#4d9d91" />
        <path d="M20 60h24m-24 7h17m30-7h24m-24 7h17m30-7h24m-24 7h17" stroke="#64779b" strokeLinecap="round" strokeWidth="2" />
      </>;
    case "glassmorphism":
      return <>
        <defs>
          <linearGradient id={paintId} x2="1" y2="1" gradientUnits="objectBoundingBox">
            <stop stopColor="#d9c3ff" /><stop offset="1" stopColor="#8ee6ef" />
          </linearGradient>
        </defs>
        <rect width="160" height="90" fill={`url(#${paintId})`} />
        <circle cx="126" cy="32" r="26" fill="#e9adef" opacity=".82" />
        <circle cx="39" cy="71" r="26" fill="#7a98ef" opacity=".66" />
        <rect x="19" y="18" width="86" height="52" rx="9" fill="#fff" fillOpacity=".55" stroke="#fff" strokeOpacity=".85" />
        <rect x="92" y="39" width="49" height="33" rx="7" fill="#fff" fillOpacity=".48" stroke="#fff" strokeOpacity=".85" />
        <path d="M29 31h45m-45 11h49m-49 8h35m37 2h26m-26 8h18" stroke="#4e5890" strokeLinecap="round" strokeWidth="2" />
      </>;
    case "photo-editorial":
      return <>
        <rect width="160" height="90" fill="#f7f2eb" />
        <path d="M0 0h77v90H0z" fill="#1d3842" />
        <circle cx="54" cy="22" r="13" fill="#d2a36d" />
        <path d="M0 62 25 28l28 35 24-19v46H0z" fill="#526963" />
        <path d="M0 70 26 50l15 14 9-4 27 12v18H0z" fill="#283f3d" />
        <path d="M0 81q27-8 54-3l23 6v6H0z" fill="#172e31" />
        <path d="M87 20h32v2H87zm0 9h58v8H87zm0 12h44v7H87z" fill="#252723" />
        <path d="M87 60h48m-48 5h54m-54 5h32m-32 9h22" stroke="#81766a" />
      </>;
    case "brutalist":
      return <>
        <rect width="160" height="90" fill="#ddded9" />
        <path d="M10 9h140v72H10zM10 35h140M94 35v46" stroke="#141414" strokeWidth="3" fill="none" />
        <path d="M96 37h52v42H96z" fill="#fc613d" />
        <path d="M16 15h113v13H16zm2 29h67v7H18zm0 14h45v5H18zm0 12h59v4H18z" fill="#141414" />
        <text x="103" y="68" fontWeight="900" fontSize="28" fill="#141414">01</text>
      </>;
    case "memphis":
      return <>
        <rect width="160" height="90" fill="#ffdc66" />
        <path d="M82 20h59l-9 43H72z" fill="#ff7c9f" />
        <path d="m113 39 45 30-40 12Z" fill="#5e59d2" />
        <circle cx="132" cy="23" r="11" fill="#41b9a0" />
        <path d="M13 21h52v7H13zm0 13h40v7H13z" fill="#25214f" />
        <path d="m13 66 7-8 7 8 7-8 7 8 7-8 7 8m24-16 7-8 7 8 7-8" stroke="#302256" strokeWidth="2" fill="none" />
        <path d="M60 71h.1m7 0h.1m7 0h.1m-14 7h.1m7 0h.1m7 0h.1" stroke="#302256" strokeWidth="2.5" strokeLinecap="round" />
      </>;
    case "zine":
      return <>
        <rect width="160" height="90" fill="#f6e8be" />
        <path d="m79 23 66-9 7 59-63 8z" fill="#315eac" />
        <path d="m76 18 65-8 7 59-64 8z" fill="#df5671" fillOpacity=".83" />
        <path d="m92 34 42-7-26 33 29-9" stroke="#f9eac4" strokeWidth="4" fill="none" />
        <path d="m10 18 62-5 3 33-63 7z" fill="#24212a" />
        <text x="16" y="40" fill="#fff1d4" fontSize="21" fontWeight="900" transform="rotate(-5 16 40)">特刊</text>
        <path d="M14 64l52-4m-52 11 45-3m-43 10 53-4" stroke="#29232a" strokeWidth="1.3" />
      </>;
    case "vintage-poster":
      return <>
        <rect width="160" height="90" fill="#f2d79b" />
        <circle cx="119" cy="32" r="21" fill="#cb5536" />
        <circle cx="119" cy="32" r="14" fill="none" stroke="#f2d79b" strokeWidth="1.6" />
        <path d="M0 60h160v11H0z" fill="#c15b37" />
        <path d="M0 71h160v9H0z" fill="#5c786e" />
        <path d="M0 80h160v10H0z" fill="#2c504d" />
        <path d="M12 18h59v9H12zm0 13h68v9H12zm0 14h44v3H12z" fill="#343431" />
      </>;
    case "paper-cut":
      return <>
        <rect width="160" height="90" fill="#f5ece3" />
        <path d="M160 16C124 8 89 23 75 49S35 81 0 75v15h160z" fill="#947e94" opacity=".24" />
        <path d="M160 13C124 5 89 20 75 46S35 78 0 72v18h160z" fill="#d3acd0" />
        <path d="M160 31c-43-7-69 4-81 21C63 74 36 83 0 83v7h160z" fill="#83678a" opacity=".22" />
        <path d="M160 28c-43-7-69 4-81 21C63 71 36 80 0 80v10h160z" fill="#b18cb5" />
        <path d="M160 45c-37-4-55 1-67 16C80 77 67 86 45 90h115z" fill="#856a9b" />
        <path d="M15 18h68v5H15zm0 10h42v3H15z" fill="#624663" />
      </>;
    case "sketch-notes":
      return <>
        <rect width="160" height="90" fill="#fff5e4" />
        <path d="m13 17 64-3 1 12-65 3z" fill="#f4d966" opacity=".76" />
        <path d="M16 21q29 1 58-3m-57 8 38-2" stroke="#665343" strokeWidth="1.5" />
        <path d="m11 40 55-2 2 36-57 1zm84 0 53 2-1 34-51-2z" stroke="#6f695f" strokeDasharray="4 2" fill="none" />
        <path d="m18 50 38-2 1 8-39 1zm85 1 37 1-1 8-36-2z" fill="#c3e1ad" />
        <path d="m19 54 32-2m-32 10 27-1m59-5 33 1m-33 7 25 1m-59-11q8-6 18 0m-5-5 5 5-6 4" stroke="#665343" fill="none" />
      </>;
    case "ink-notes":
      return <>
        <rect width="160" height="90" fill="#fbfaf6" />
        <path d="M14 20q26-6 62-4l-3 4q-36-1-59 4zm0 8q20-4 49-4l-4 3q-28 0-45 3z" fill="#262521" />
        <path d="M18 67q15-20 33-22 13 1 21 12l13 12m-29-6q21 0 31 7l-12 4M105 45q17 4 34-1m-33 11q16 4 32 0m-29 11q12 1 26-1" fill="none" stroke="#34302a" strokeWidth="1.5" strokeLinecap="round" />
        <path d="M94 46q15-11 47-9l-1 2q-24-1-43 10z" fill="#b8503e" />
        <circle cx="33" cy="58" r="3" fill="#b8503e" />
      </>;
    case "chalkboard":
      return <>
        <rect width="160" height="90" fill="#253c37" />
        <path d="M12 17q36 2 72-1m-72 8q28-1 49-1M12 36q30 1 53-1l-1 34-51 1Zm84 0 51 1-1 32-51 1zM20 46h29m-29 8 35-1m-35 9 24-1" fill="none" stroke="#e0e9d8" strokeWidth="1.3" strokeLinecap="round" />
        <path d="M70 52h19m-5-5 5 5-5 5m19 4 10-14 9 9 9-12 9 17z" fill="none" stroke="#f7dc89" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
        <path d="M12 79h134" stroke="#c1d6ca" strokeWidth=".7" opacity=".5" />
      </>;
    case "ink-wash":
      return <>
        <defs>
          <linearGradient id={paintId} x2="0" y2="1" gradientUnits="objectBoundingBox">
            <stop stopColor="#66736f" stopOpacity=".63" /><stop offset="1" stopColor="#66736f" stopOpacity="0" />
          </linearGradient>
        </defs>
        <rect width="160" height="90" fill="#f8f5e9" />
        <path d="M0 68c17-6 22-28 37-24 8 2 10 13 22 11 7-1 14-12 25-7 13 6 15 16 43 16l33 3v23H0z" fill={`url(#${paintId})`} />
        <path d="M0 76c14-4 22-13 31-13s16 11 29 9 24-3 34 1 26 7 66 9v8H0z" fill="#536961" opacity=".22" />
        <path d="M111 18q13-3 29-2m-25 6q10-2 20-1" stroke="#414540" strokeWidth="1.5" />
        <rect x="138" y="28" width="7" height="7" fill="#ad473a" />
      </>;
    case "pixel-art":
      return <g shapeRendering="crispEdges">
        <rect width="160" height="90" fill="#242453" />
        <path d="M0 15H160M0 30H160M0 45H160M0 60H160M0 75H160M20 0V90M40 0V90M60 0V90M80 0V90M100 0V90M120 0V90M140 0V90" stroke="#3c3d70" />
        <path d="M12 12h136v17H12z" fill="#5354a5" />
        <path d="M18 17h60v7H18zm68 0h25v7H86zm45 0h11v7h-11z" fill="#d8d8ff" />
        <path d="M20 47h33v23H20zm5-5h23v5H25zm0 28h23v5H25z" fill="#70dfc1" />
        <path d="M25 52h6v5h-6zm17 0h6v5h-6zm-13 9h14v5H29z" fill="#242453" />
        <path d="M80 49h61v5H80zm0 11h40v5H80zm0 11h51v5H80z" fill="#b2a9f6" />
      </g>;
    default:
      return <>
        <rect width="160" height="90" fill="#f6f7fa" />
        <path d="M13 16h82v7H13zm0 12h53v3H13z" fill="#243955" />
        <rect x="13" y="41" width="63" height="35" rx="4" fill="#dce7f7" />
        <rect x="84" y="41" width="63" height="35" rx="4" fill="#e7edf4" />
        <path d="M21 51h34m-34 7h44m-44 7h26m36-14h42m-42 7h37m-37 7h26" stroke="#6686ad" strokeWidth="2" />
      </>;
  }
}

export function VisualStylePreview({ visualStyle, title }: { visualStyle: string; title?: string }) {
  const paintId = useId();
  return (
    <svg viewBox="0 0 160 90" className="presentation-style-thumb" aria-hidden="true">
      {title && <title>{title}</title>}
      {slideArtwork(visualStyle, paintId)}
    </svg>
  );
}
