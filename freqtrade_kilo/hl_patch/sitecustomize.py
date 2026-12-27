"""Patch ccxt Hyperliquid: l'API a retire le type metaAndAssetCtxs (422).

fetch_swap_markets utilise desormais le type meta (univers seul, sans ctxs),
fetch_hip3_markets retourne vide (non utilise), fetch_funding_rates passe
par predictedFundings. A retirer quand ccxt/freqtrade corrigeront upstream.
"""
try:
    import ccxt
    import ccxt.async_support as ccxt_async

    def _swap_markets(self, params=None):
        response = self.publicPostInfo({"type": "meta"})
        universe = self.safe_list(response, "universe", [])
        result = []
        for i in range(len(universe)):
            data = dict(self.safe_dict(universe, i, {}))
            data["baseId"] = i
            result.append(data)
        return self.parse_markets(result)

    async def _swap_markets_async(self, params=None):
        response = await self.publicPostInfo({"type": "meta"})
        universe = self.safe_list(response, "universe", [])
        result = []
        for i in range(len(universe)):
            data = dict(self.safe_dict(universe, i, {}))
            data["baseId"] = i
            result.append(data)
        return self.parse_markets(result)

    def _hip3_empty(self, params=None):
        return []

    async def _hip3_empty_async(self, params=None):
        return []

    for cls in (ccxt.hyperliquid,):
        cls.fetch_swap_markets = _swap_markets
        cls.fetch_hip3_markets = _hip3_empty
    for cls in (ccxt_async.hyperliquid,):
        cls.fetch_swap_markets = _swap_markets_async
        cls.fetch_hip3_markets = _hip3_empty_async
except Exception:
    pass

# UptimeRobot controle en HEAD; l'API Freqtrade ne repond qu'en GET (405).
# Convertit HEAD en GET au niveau Starlette et retire le corps de reponse.
try:
    from starlette.applications import Starlette

    _orig_call = Starlette.__call__

    async def _head_as_get(self, scope, receive, send):
        if scope.get("type") == "http" and scope.get("method") == "HEAD":
            scope = dict(scope, method="GET")

            async def send_no_body(message):
                if message["type"] == "http.response.body":
                    message = dict(message, body=b"")
                await send(message)

            await _orig_call(self, scope, receive, send_no_body)
        else:
            await _orig_call(self, scope, receive, send)

    Starlette.__call__ = _head_as_get
except Exception:
    pass
