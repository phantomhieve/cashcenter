(function () {
    'use strict';

    var scriptEl = document.currentScript || document.getElementById('perf-beacon-script');
    if (!scriptEl) return;

    var beaconUrl = scriptEl.getAttribute('data-url');
    var csrfToken = scriptEl.getAttribute('data-csrf');
    if (!beaconUrl || !csrfToken || !window.performance || !window.fetch) return;

    function roundMs(val) {
        if (typeof val !== 'number' || !isFinite(val) || val < 0) return -1;
        return Math.round(val);
    }

    function sendMetrics() {
        try {
            var navEntries = performance.getEntriesByType && performance.getEntriesByType('navigation');
            var nav = navEntries && navEntries.length ? navEntries[0] : null;
            if (!nav) return;

            var fcpEntries = performance.getEntriesByName && performance.getEntriesByName('first-contentful-paint');
            var fcp = fcpEntries && fcpEntries.length ? fcpEntries[0].startTime : -1;

            var resEntries = (performance.getEntriesByType && performance.getEntriesByType('resource')) || [];
            var slowRes = 0;
            var slowResMax = 0;
            for (var i = 0; i < resEntries.length; i++) {
                var d = resEntries[i].duration || 0;
                if (d >= 500) slowRes++;
                if (d > slowResMax) slowResMax = d;
            }

            var tlsMs = nav.secureConnectionStart > 0
                ? roundMs(nav.connectEnd - nav.secureConnectionStart)
                : 0;

            var payload = {
                path: window.location.pathname || '/',
                nav_type: nav.type || 'navigate',
                proto: nav.nextHopProtocol || 'unknown',
                dns_ms: roundMs(nav.domainLookupEnd - nav.domainLookupStart),
                tcp_ms: roundMs(nav.connectEnd - nav.connectStart),
                tls_ms: tlsMs,
                ttfb_ms: roundMs(nav.responseStart - nav.requestStart),
                download_ms: roundMs(nav.responseEnd - nav.responseStart),
                dom_ms: roundMs(nav.domContentLoadedEventEnd - nav.startTime),
                load_ms: roundMs(nav.loadEventEnd - nav.startTime),
                fcp_ms: roundMs(fcp),
                transfer_kb: roundMs((nav.transferSize || 0) / 1024),
                res_count: resEntries.length,
                slow_res: slowRes,
                slow_res_max_ms: roundMs(slowResMax)
            };

            fetch(beaconUrl, {
                method: 'POST',
                credentials: 'same-origin',
                keepalive: true,
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': csrfToken
                },
                body: JSON.stringify(payload)
            }).catch(function () {});
        } catch (e) {
            // Never interfere with user interaction
        }
    }

    if (document.readyState === 'complete') {
        setTimeout(sendMetrics, 0);
    } else {
        window.addEventListener('load', function () {
            setTimeout(sendMetrics, 0);
        });
    }
})();
