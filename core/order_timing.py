"""Order duration, stock overnight routing and verified Paper option sessions."""
import copy

STOCK_TIFS = ('DAY', 'GTC', 'OVERNIGHT')


def order_tif(order):
    default = 'GTC' if order.get('intent') == 'CLOSE' else 'DAY'
    value = order.get('tif')
    value = default if value is None else str(value).strip().upper()
    if order.get('option_type') == 'STOCK':
        if value not in STOCK_TIFS:
            raise ValueError('Stock time in force must be DAY, GTC or OVERNIGHT')
        if value == 'OVERNIGHT' and order.get('currency', 'USD') != 'USD':
            raise ValueError('Overnight trading requires a USD stock contract')
    elif (order.get('option_type') in ('CALL', 'PUT') and order.get('intent', 'OPEN') == 'OPEN'
          and not order.get('isRollover')):
        if value not in ('DAY', 'GTC'):
            raise ValueError('Opening option limit orders support DAY or GTC')
    elif value != default:
        raise ValueError('Unsupported time in force for this order')
    return value


def routed_contract(contract, tif):
    if tif != 'OVERNIGHT':
        return contract
    if getattr(contract, 'secType', '') != 'STK' or getattr(contract, 'currency', '') != 'USD':
        raise ValueError('Overnight trading requires a USD stock contract')
    if not getattr(contract, 'conId', 0):
        raise ValueError('An exact stock contract is required for overnight trading')
    routed = copy.copy(contract)
    routed.exchange = 'OVERNIGHT'
    return routed


# Only routes acknowledged in the dated Paper acceptance record.
PAPER_EXTENDED_OPTIONS = ('NVDA',)


def paper_option_sessions(conn):
    account = getattr(conn, 'account_id', '') or ''
    if (account.startswith('DU') and conn.port == 4002 and conn.readonly is False
            and conn.is_connected() and conn.ib.managedAccounts() == [account]):
        return PAPER_EXTENDED_OPTIONS
    return ()


def extended_option_contract(conn, contract):
    if (contract.secType != 'OPT' or contract.symbol not in paper_option_sessions(conn)
            or contract.currency != 'USD' or contract.multiplier != '100'
            or contract.tradingClass != contract.symbol or not contract.conId):
        raise ValueError('Extended hours require a verified Paper account and an eligible standard option')
    if contract.exchange == 'SMART':
        return contract
    routed = copy.copy(contract)
    routed.exchange = 'SMART'
    details = conn._bounded_order_read(conn.ib.reqContractDetails, routed, timeout_seconds=3)
    if not any(d.contract.conId == routed.conId and 'SMART' in d.validExchanges.split(',') for d in details):
        raise ValueError('SMART routing is unavailable for this option')
    return routed
