// One closure: top-level vars must not become window globals.
// Page scripts check toString() for "[native code]".
(function() {
var _toStr = Function.prototype.toString;
var _nativeNames = new WeakMap();
var _toStrProxy = new Proxy(_toStr, {
    apply: function(target, self, args) {
        if (_nativeNames.has(self)) return _nativeNames.get(self);
        return Reflect.apply(target, self, args);
    }
});
_nativeNames.set(_toStrProxy, 'function toString() { [native code] }');
try {
    Object.defineProperty(Function.prototype, 'toString', {
        value: _toStrProxy, writable: true, configurable: true, enumerable: false
    });
} catch (e) {}

function N(fn, name) {
    try { _nativeNames.set(fn, 'function ' + name + '() { [native code] }'); } catch (e) {}
    return fn;
}

function _same(a, b) {
    try { return JSON.stringify(a) === JSON.stringify(b); } catch (e) { return a === b; }
}

function spoof(proto, prop, value, brand, current) {
    try {
        if (_same(current, value)) return;
        var old = Object.getOwnPropertyDescriptor(proto, prop) || {};
        var holder = {};
        Object.defineProperty(holder, prop, {
            get: function() {
                if (brand && !(this instanceof brand)) throw new TypeError('Illegal invocation');
                return value;
            },
            configurable: true
        });
        var g = Object.getOwnPropertyDescriptor(holder, prop).get;
        try { Object.defineProperty(g, 'name', { value: 'get ' + prop }); } catch (e) {}
        N(g, 'get ' + prop);
        Object.defineProperty(proto, prop, {
            get: g,
            set: old.set,
            enumerable: old.enumerable !== undefined ? old.enumerable : true,
            configurable: true
        });
    } catch (e) {}
}

spoof(Navigator.prototype, 'platform', '__STEALTH_PLATFORM__', Navigator, navigator.platform);
spoof(Navigator.prototype, 'maxTouchPoints', 0, Navigator, navigator.maxTouchPoints);
if (__STEALTH_HAS_FP__) {
    spoof(Navigator.prototype, 'hardwareConcurrency', __STEALTH_HARDWARE_CONCURRENCY__, Navigator, navigator.hardwareConcurrency);
    spoof(Navigator.prototype, 'deviceMemory', __STEALTH_DEVICE_MEMORY__, Navigator, navigator.deviceMemory);
}

// Stock Chrome: navigator.webdriver === false, not undefined.
try { delete navigator.webdriver; } catch (e) {}
spoof(Navigator.prototype, 'webdriver', false, Navigator, navigator.webdriver);

// Patch only when a profile geo is saved. Same frozen array every read.
if (__STEALTH_HAS_GEO__) {
    spoof(Navigator.prototype, 'language', '__STEALTH_LOCALE__', Navigator, navigator.language);
    spoof(Navigator.prototype, 'languages', Object.freeze(__STEALTH_LANGUAGES_JSON__), Navigator, navigator.languages);
}

// Leave every other resolvedOptions() field real.
(function() {
    if (!__STEALTH_HAS_GEO__) return;
    try {
        var proto = Intl.DateTimeFormat.prototype;
        var orig = proto.resolvedOptions;
        if (orig.call(new Intl.DateTimeFormat()).timeZone === '__STEALTH_TIMEZONE__') return;
        Object.defineProperty(proto, 'resolvedOptions', {
            value: N(function resolvedOptions() {
                var r = orig.apply(this, arguments);
                r.timeZone = '__STEALTH_TIMEZONE__';
                return r;
            }, 'resolvedOptions'),
            writable: true, configurable: true, enumerable: false
        });
    } catch (e) {}
})();

// outerWidth and outerHeight are never patched.
(function spoof_screen() {
    if (!__STEALTH_HAS_FP__) return;
    try {
        var w = __STEALTH_SCREEN_WIDTH__;
        var h = __STEALTH_SCREEN_HEIGHT__;
        var dpr = __STEALTH_DEVICE_PIXEL_RATIO__;
        var availInset = __STEALTH_SCREEN_AVAIL_INSET__;
        var props = {
            width: w,
            height: h,
            availWidth: w,
            availHeight: h - availInset,
            colorDepth: 24,
            pixelDepth: 24
        };
        Object.keys(props).forEach(function(key) {
            spoof(Screen.prototype, key, props[key], Screen, screen[key]);
        });
        // Own accessor of window, not the prototype.
        spoof(window, 'devicePixelRatio', dpr, null, window.devicePixelRatio);
    } catch (e) {}
})();

// CDP's override is lost when its session disconnects.
(function spoof_geolocation() {
    if (!__STEALTH_HAS_GEO__) return;
    try {
        var lat = __STEALTH_LATITUDE__;
        var lng = __STEALTH_LONGITUDE__;
        var accuracy = __STEALTH_ACCURACY__;
        var nextWatchId = 1;
        var watches = {};

        function buildCoords() {
            var data = {
                latitude: lat,
                longitude: lng,
                accuracy: accuracy,
                altitude: null,
                altitudeAccuracy: null,
                heading: null,
                speed: null
            };
            data.toJSON = function() {
                return {
                    latitude: this.latitude,
                    longitude: this.longitude,
                    accuracy: this.accuracy,
                    altitude: this.altitude,
                    altitudeAccuracy: this.altitudeAccuracy,
                    heading: this.heading,
                    speed: this.speed
                };
            };
            try {
                if (typeof GeolocationCoordinates !== 'undefined' &&
                    GeolocationCoordinates.prototype) {
                    return Object.create(GeolocationCoordinates.prototype, {
                        latitude: { value: lat, enumerable: true },
                        longitude: { value: lng, enumerable: true },
                        accuracy: { value: accuracy, enumerable: true },
                        altitude: { value: null, enumerable: true },
                        altitudeAccuracy: { value: null, enumerable: true },
                        heading: { value: null, enumerable: true },
                        speed: { value: null, enumerable: true },
                        toJSON: { value: data.toJSON }
                    });
                }
            } catch (e) {}
            return data;
        }

        function buildPosition() {
            var coords = buildCoords();
            var ts = Date.now();
            var pos = {
                coords: coords,
                timestamp: ts,
                toJSON: function() {
                    return {
                        coords: coords.toJSON ? coords.toJSON() : coords,
                        timestamp: ts
                    };
                }
            };
            try {
                if (typeof GeolocationPosition !== 'undefined' &&
                    GeolocationPosition.prototype) {
                    return Object.create(GeolocationPosition.prototype, {
                        coords: { value: coords, enumerable: true },
                        timestamp: { value: ts, enumerable: true },
                        toJSON: { value: pos.toJSON }
                    });
                }
            } catch (e) {}
            return pos;
        }

        function getCurrentPosition(success, error, options) {
            if (typeof success === 'function') {
                setTimeout(function() { success(buildPosition()); }, 0);
            }
        }

        function watchPosition(success, error, options) {
            var id = nextWatchId++;
            getCurrentPosition(success, error, options);
            watches[id] = setInterval(function() {
                if (typeof success === 'function') {
                    success(buildPosition());
                }
            }, 1000);
            return id;
        }

        function clearWatch(id) {
            if (watches[id]) {
                clearInterval(watches[id]);
                delete watches[id];
            }
        }

        if (navigator.geolocation) {
            try {
                navigator.geolocation.getCurrentPosition = getCurrentPosition;
                navigator.geolocation.watchPosition = watchPosition;
                navigator.geolocation.clearWatch = clearWatch;
                N(getCurrentPosition, 'getCurrentPosition');
                N(watchPosition, 'watchPosition');
                N(clearWatch, 'clearWatch');
            } catch (e) {
                Object.defineProperty(navigator, 'geolocation', {
                    value: {
                        getCurrentPosition: getCurrentPosition,
                        watchPosition: watchPosition,
                        clearWatch: clearWatch
                    },
                    configurable: true
                });
            }
        }

        if (navigator.permissions && navigator.permissions.query) {
            var origQuery = navigator.permissions.query.bind(navigator.permissions);
            navigator.permissions.query = function(desc) {
                try {
                    if (desc && desc.name === 'geolocation') {
                        var status = { state: 'granted', onchange: null };
                        try {
                            if (typeof PermissionStatus !== 'undefined' &&
                                PermissionStatus.prototype) {
                                status = Object.create(PermissionStatus.prototype);
                                Object.defineProperty(status, 'state', {
                                    value: 'granted',
                                    enumerable: true,
                                    configurable: true
                                });
                                Object.defineProperty(status, 'name', {
                                    value: 'geolocation',
                                    enumerable: true,
                                    configurable: true
                                });
                                status.onchange = null;
                            }
                        } catch (e2) {}
                        return Promise.resolve(status);
                    }
                } catch (e) {}
                return origQuery(desc);
            };
            N(navigator.permissions.query, 'query');
        }
    } catch (e) {}
})();

// Drop real ICE candidates. Do not invent a replacement address.
(function spoof_webrtc() {
    try {
        var OrigPC = window.RTCPeerConnection || window.webkitRTCPeerConnection;
        if (!OrigPC) return;

        function fireCandidate(pc, handler, candidate) {
            if (typeof handler !== 'function') return;
            var ev;
            try {
                ev = new Event('icecandidate');
            } catch (e) {
                ev = { type: 'icecandidate' };
            }
            ev.candidate = candidate;
            try { handler.call(pc, ev); } catch (e) {}
        }

        function emitEnd(pc, handler) {
            if (!handler) return;
            setTimeout(function() {
                fireCandidate(pc, handler, null);
            }, 5);
        }

        function wrapPc(pc) {
            var syntheticDone = false;
            var _onicecandidate = null;

            function currentHandler() {
                return _onicecandidate;
            }

            function maybeEmit() {
                if (syntheticDone) return;
                syntheticDone = true;
                emitEnd(pc, currentHandler());
            }

            var origAddEventListener = pc.addEventListener.bind(pc);
            pc.addEventListener = function(type, listener, options) {
                if (type === 'icecandidate' && typeof listener === 'function') {
                    if (!_onicecandidate) _onicecandidate = listener;
                    return origAddEventListener(type, function(ev) {
                        if (ev && ev.candidate) return;
                    }, options);
                }
                return origAddEventListener(type, listener, options);
            };

            try {
                Object.defineProperty(pc, 'onicecandidate', {
                    get: function() { return _onicecandidate; },
                    set: function(fn) {
                        _onicecandidate = fn;
                    },
                    configurable: true
                });
            } catch (e) {}

            var origSetLocal = pc.setLocalDescription.bind(pc);
            pc.setLocalDescription = function(desc) {
                var result = origSetLocal(desc);
                var after = function() { maybeEmit(); };
                if (result && typeof result.then === 'function') {
                    return result.then(function(v) { after(); return v; });
                }
                after();
                return result;
            };

            var origCreateOffer = pc.createOffer.bind(pc);
            pc.createOffer = function() {
                var result = origCreateOffer.apply(pc, arguments);
                if (result && typeof result.then === 'function') {
                    return result.then(function(offer) {
                        setTimeout(maybeEmit, 20);
                        return offer;
                    });
                }
                setTimeout(maybeEmit, 20);
                return result;
            };

            try {
                var origCreateDataChannel = pc.createDataChannel.bind(pc);
                pc.createDataChannel = function() {
                    var ch = origCreateDataChannel.apply(pc, arguments);
                    setTimeout(maybeEmit, 30);
                    return ch;
                };
            } catch (e) {}

            return pc;
        }

        function PatchedRTCPeerConnection(config, constraints) {
            // Keep the caller's ICE policy.
            var pc = constraints !== undefined
                ? new OrigPC(config, constraints)
                : new OrigPC(config);
            return wrapPc(pc);
        }

        PatchedRTCPeerConnection.prototype = OrigPC.prototype;
        Object.keys(OrigPC).forEach(function(k) {
            try { PatchedRTCPeerConnection[k] = OrigPC[k]; } catch (e) {}
        });
        try {
            Object.defineProperty(PatchedRTCPeerConnection, 'name', {
                value: 'RTCPeerConnection'
            });
        } catch (e) {}
        try {
            PatchedRTCPeerConnection.generateCertificate = OrigPC.generateCertificate;
        } catch (e) {}

        N(PatchedRTCPeerConnection, 'RTCPeerConnection');
        window.RTCPeerConnection = PatchedRTCPeerConnection;
        if (window.webkitRTCPeerConnection) {
            window.webkitRTCPeerConnection = PatchedRTCPeerConnection;
        }
    } catch (e) {}
})();

spoof(Navigator.prototype, 'doNotTrack', null, Navigator, navigator.doNotTrack);

// Never overwrite window.chrome or add an empty chrome.runtime.
if (typeof window.chrome === 'undefined') {
    window.chrome = {};
}
})();
