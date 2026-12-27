"""Read one permitted brief. Optionally set PRICERANGER_BAND=pulse_qr and PRICERANGER_ASSET=BTC."""

import asyncio
import json
import os

from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport


async def main():
    token = (os.environ.get('PRICERANGER_MCP_TOKEN', '').strip()
             or os.environ.get('PRICERANGER_TOKEN', '').strip())
    if not token:
        raise SystemExit('Set PRICERANGER_MCP_TOKEN to your personal PriceRanger token. Never put it in this script.')
    transport = StreamableHttpTransport(
        url=os.environ.get('PRICERANGER_MCP_URL', 'https://priceranger.ai/mcp'),
        headers={'Authorization': 'Bearer ' + token},
    )
    async with Client(transport) as client:
        identity = json.loads((await client.call_tool('whoami', {})).content[0].text)
        if identity.get('endpoint_profile') != 'analytics':
            raise SystemExit('This example is for the public read-only analytics profile, not the private desk.')
        band = os.environ.get('PRICERANGER_BAND', 'baseline').strip()
        asset = os.environ.get('PRICERANGER_ASSET', '').strip().upper()
        selected = band != 'baseline'
        result = await client.call_tool('list_assets', {'full': True} if selected else {})
        catalog = json.loads(result.content[0].text)
        assets = catalog['allowed_to_you']
        if not assets:
            raise SystemExit('This token has no asset access. Check MCP Access in Settings.')
        if selected:
            library = catalog.get('band_library') or {}
            entry = next((b for b in library.get('bands', []) if b['id'] == band), None)
            if not entry:
                raise SystemExit('Requested band unavailable. Check list_assets(full=true).')
            assets = [s for s in assets if s in entry['assets']['1']]
        if not assets or (asset and asset not in assets):
            raise SystemExit('No permitted asset for this selection. Check list_assets(full=true).')
        args = {'asset': asset or assets[0], 'compact': True}
        if selected:
            args['band'] = band
        result = await client.call_tool('get_agent_brief', args)
        brief = json.loads(result.content[0].text)
        if selected and ((brief.get('band') or {}).get('id') != band or brief.get('asset') != args['asset']):
            raise SystemExit('Unexpected forecast identity; refusing a substitute brief.')
        print(json.dumps(brief, indent=2))


if __name__ == '__main__':
    asyncio.run(main())
