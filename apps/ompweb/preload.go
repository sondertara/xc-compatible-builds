package ompweb

// ExtraPreloadJS polyfills DOM/Web APIs used by ompweb that are missing in
// WebKitGTK 2.38.6 (Safari 16.0). Must remain strictly ES2020-compatible.
const ExtraPreloadJS = `(function () {
  "use strict";

  if (typeof Element !== "undefined" && Element.prototype && typeof Element.prototype.checkVisibility !== "function") {
    Element.prototype.checkVisibility = function (options) {
      if (!this || !this.isConnected) {
        return false;
      }
      var checkCSS = !!(options && (options.checkVisibilityCSS || options.visibilityProperty));
      var checkOpacity = !!(options && (options.checkOpacity || options.opacityProperty));
      var el = this;
      while (el && el.nodeType === 1) {
        var style = typeof window.getComputedStyle === "function" ? window.getComputedStyle(el) : null;
        if (style) {
          if (style.display === "none") {
            return false;
          }
          if (el === this && style.display === "contents") {
            return false;
          }
          if (checkCSS && (style.visibility === "hidden" || style.visibility === "collapse")) {
            return false;
          }
          if (checkOpacity && parseFloat(style.opacity) === 0) {
            return false;
          }
        }
        el = el.parentElement;
      }
      return true;
    };
  }

  if (typeof URL === "function" && typeof URL.canParse !== "function") {
    URL.canParse = function (url, base) {
      try {
        if (arguments.length >= 2 && base !== undefined) {
          new URL(String(url), String(base));
        } else {
          new URL(String(url));
        }
        return true;
      } catch (e) {
        return false;
      }
    };
  }

  if (typeof Array !== "undefined" && Array.prototype && typeof Array.prototype.findLast !== "function") {
    Object.defineProperty(Array.prototype, "findLast", {
      value: function (predicate, thisArg) {
        if (typeof predicate !== "function") {
          throw new TypeError("predicate must be a function");
        }
        var o = Object(this);
        var len = o.length >>> 0;
        for (var i = len - 1; i >= 0; i--) {
          var v = o[i];
          if (predicate.call(thisArg, v, i, o)) {
            return v;
          }
        }
        return undefined;
      },
      writable: true,
      configurable: true,
      enumerable: false
    });
  }

  if (typeof Array !== "undefined" && Array.prototype && typeof Array.prototype.findLastIndex !== "function") {
    Object.defineProperty(Array.prototype, "findLastIndex", {
      value: function (predicate, thisArg) {
        if (typeof predicate !== "function") {
          throw new TypeError("predicate must be a function");
        }
        var o = Object(this);
        var len = o.length >>> 0;
        for (var i = len - 1; i >= 0; i--) {
          if (predicate.call(thisArg, o[i], i, o)) {
            return i;
          }
        }
        return -1;
      },
      writable: true,
      configurable: true,
      enumerable: false
    });
  }
})();
`
