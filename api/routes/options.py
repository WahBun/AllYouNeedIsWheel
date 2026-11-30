"""
Options API routes
"""

from flask import Blueprint, request, jsonify, current_app
from api.services.options_service import OptionsService
from api.services.futures_orders import CompletedHistoryUnavailable
import traceback
import logging
import math
import time
import json
import datetime
import re

# Set up logger
logger = logging.getLogger('api.routes.options')

bp = Blueprint('options', __name__, url_prefix='/api/options')
options_service = OptionsService()

@bp.route('/market-session', methods=['GET'])
def get_market_session():
    try:
        from core.market_session import market_session
        response = jsonify(market_session())
        response.headers['Cache-Control'] = 'no-store'
        return response
    except Exception:
        logger.exception('Market session lookup failed')
        return jsonify(error='Market session unavailable'), 503

# Market status is now checked directly in the route functions

# Helper function to check market status with better error handling
@bp.route('/otm', methods=['GET'])
def otm_options():
    """
    Get option data based on OTM percentage from current price.
    """
    # Get parameters from request
    ticker = request.args.get('tickers')
    otm_percentage = float(request.args.get('otm', 10))
    option_type = request.args.get('optionType')  # Parameter for filtering by option type
    expiration = request.args.get('expiration')   # New parameter for filtering by expiration date
    strike = None
    if 'strike' in request.args:
        try:
            strike = float(request.args['strike'])
            if not math.isfinite(strike) or strike <= 0 or option_type not in ['CALL', 'PUT']:
                raise ValueError()
            datetime.datetime.strptime(expiration or '', '%Y%m%d')
        except (ValueError, TypeError):
            return jsonify(error='Invalid exact strike selection'), 400
    
    # Validate option_type if provided
    if option_type and option_type not in ['CALL', 'PUT']:
        return jsonify({"error": f"Invalid option_type: {option_type}. Must be 'CALL' or 'PUT'"}), 400
    
    # Use the existing module-level instance instead of creating a new one
    # Call the service with appropriate parameters including the new option_type and expiration
    result = options_service.get_otm_options(
        ticker=ticker,
        otm_percentage=otm_percentage,
        option_type=option_type,
        expiration=expiration,
        **({'strike': strike} if strike is not None else {})
    )
    
    return jsonify(result)

@bp.route('/strikes', methods=['GET'])
def option_strikes():
    ticker = request.args.get('ticker', '').strip().upper()
    expiration = request.args.get('expiration', '')
    kind = request.args.get('optionType')
    try:
        if not ticker or len(ticker) > 15 or not all(c.isalnum() or c in '.-' for c in ticker) or kind not in ['CALL', 'PUT']:
            raise ValueError()
        datetime.datetime.strptime(expiration, '%Y%m%d')
    except ValueError:
        return jsonify(error='Invalid contract selection'), 400
    try:
        conn = options_service._ensure_connection()
        if not conn:
            return jsonify(error='IB connection unavailable'), 503
        response = jsonify(strikes=conn.get_option_strikes(ticker, expiration, 'C' if kind == 'CALL' else 'P'))
        response.headers['Cache-Control'] = 'no-store'
        return response
    except Exception:
        logger.exception('Strike list query failed for %s %s %s', ticker, expiration, kind)
        return jsonify(error='Strike list unavailable; please retry'), 503

@bp.route('/stock-quotes', methods=['GET'])
def stock_quotes():
    symbols = list(dict.fromkeys(s.strip().upper() for s in request.args.get('tickers', '').split(',')))
    if not 1 <= len(symbols) <= 32 or any(not re.fullmatch(r'[A-Z0-9.-]{1,15}', s) for s in symbols):
        return jsonify(error='Invalid tickers'), 400
    try:
        conn = options_service._ensure_connection()
        if not conn:
            return jsonify(error='IB connection unavailable'), 503
        diagnostics = request.args.get('diagnostics') == '1'
        response = jsonify(data=conn.get_stock_quote_batch(symbols, **({'diagnostics': True} if diagnostics else {})))
        response.headers['Cache-Control'] = 'no-store'
        return response
    except Exception:
        logger.exception('Stock quote batch failed')
        return jsonify(error='Stock quotes unavailable'), 503


@bp.route('/stock-price', methods=['GET'])
def get_stock_price():
    """
    Get the current stock price for one or more tickers.
    This is a lightweight endpoint that only returns stock prices.
    """
    # Get ticker(s) from request
    tickers_param = request.args.get('tickers', '')
    if not tickers_param:
        return jsonify({"error": "No tickers provided"}), 400
    
    # Split tickers on commas if multiple are provided
    tickers = [t.strip() for t in tickers_param.split(',')]
    
    # Get stock prices for the tickers
    prices = {}
    try:
        for ticker in tickers:
            if ticker:
                # Use the options service to get the stock price without option data
                price = options_service.get_stock_price(ticker)
                prices[ticker] = price
        
        return jsonify({
            "status": "success",
            "data": prices
        })
    except Exception as e:
        logger.error(f"Error getting stock price for {tickers_param}: {str(e)}")
        logger.error(traceback.format_exc())
        return jsonify({"error": str(e), "status": "error"}), 500

@bp.route('/order', methods=['POST'])
def save_order():
    """
    Save an option order to the database
    """
    try:
        # Get order data from request
        order_data = request.json
        if not order_data:
            return jsonify({"error": "No order data provided"}), 400

        # Entry orders must use this generic endpoint. Close orders are built
        # server-side from a live position through /close-order.
        order_data = dict(order_data)
        if str(order_data.get('action', '')).strip().upper() != 'SELL':
            return jsonify({
                "error": (
                    "Entry orders must be SELL TO OPEN. Close orders must be "
                    "created from the exact position in Portfolio."
                )
            }), 400
        order_data['intent'] = 'OPEN'
        order_data['isRollover'] = False
        for field in (
            'con_id', 'account_id', 'contract_multiplier',
            'exchange', 'currency', 'local_symbol'
        ):
            order_data.pop(field, None)
            
        try:
            order_data = options_service.validate_order_data(order_data)
        except ValueError as error:
            return jsonify({"error": str(error)}), 400

        configured_account = str(options_service.config.get('account_id', '') or '').strip()
        if not configured_account:
            return jsonify({
                "error": "An explicit IB account must be configured before staging an order"
            }), 503
        order_data['account_id'] = configured_account
        
        # Save order to database
        order_id, created = options_service.db.save_entry_order(order_data)
        if not created:
            return jsonify({
                "success": False,
                "error": "An active entry order already exists for this contract. Refresh Orders before continuing.",
                "order_id": order_id
            }), 409
        
        if order_id:
            return jsonify({"success": True, "order_id": order_id}), 201
        else:
            return jsonify({"error": "Failed to save order"}), 500
    except Exception as e:
        logger.error(f"Error saving order: {str(e)}")
        logger.error(traceback.format_exc())
        return jsonify({"error": str(e)}), 500

@bp.route('/close-order', methods=['POST'])
def stage_close_order():
    """Stage a position-closing order locally without sending it to IB."""
    try:
        db = current_app.config.get('database') or options_service.db
        response, status_code = options_service.stage_close_order(request.json, db)
        return jsonify(response), status_code
    except Exception as e:
        logger.error(f"Error staging close order: {str(e)}")
        logger.error(traceback.format_exc())
        return jsonify({"error": str(e)}), 500

@bp.route('/pending-orders', methods=['GET'])
def get_pending_orders():
    """
    Get pending option orders from the database
    
    Query parameters:
        executed (bool): Whether to fetch executed orders (default: false)
        isRollover (bool): Whether to fetch only rollover orders (default: None = all orders)
    """
    try:
        # Get executed parameter (optional)
        executed = request.args.get('executed', 'false').lower() == 'true'
        if executed and request.args.get('view') == 'records':
            return jsonify(options_service.get_executed_records())
        
        # Get isRollover parameter (optional)
        is_rollover_param = request.args.get('isRollover')
        is_rollover = None
        if is_rollover_param is not None:
            is_rollover = is_rollover_param.lower() == 'true'
        
        orders = options_service.get_pending_orders_with_ib(
            executed=executed,
            is_rollover=is_rollover,
            force_refresh=not executed and is_rollover is None
        )
        
        return jsonify({"orders": orders})
    except CompletedHistoryUnavailable as error:
        response = jsonify(error=str(error), code='COMPLETED_HISTORY_UNAVAILABLE')
        response.headers['Retry-After'] = '15'
        return response, 503
    except Exception as e:
        logger.error(f"Error getting pending orders: {str(e)}")
        logger.error(traceback.format_exc())
        return jsonify({"error": str(e)}), 500

@bp.route('/order/<int:order_id>', methods=['DELETE'])
def delete_order(order_id):
    """
    Delete/cancel an order from the database.
    
    Args:
        order_id (int): ID of the order to delete
        
    Returns:
        JSON response with success status
    """
    logger.info(f"DELETE /order/{order_id} request received")
    
    try:
        # Get the database instance
        db = current_app.config.get('database')
        if not db:
            logger.error("Database not initialized")
            return jsonify({"error": "Database not initialized"}), 500
            
        # Try to get the order first to ensure it exists
        order = db.get_order(order_id)
        if not order:
            logger.error(f"Order with ID {order_id} not found")
            return jsonify({"error": f"Order with ID {order_id} not found"}), 404

        if order.get('status') != 'pending' or order.get('executed'):
            return jsonify({
                "error": "Only a local pending order can be deleted; cancel active IB orders instead"
            }), 409
            
        # Delete the order
        success = db.delete_order(order_id)
        
        if success:
            logger.info(f"Order with ID {order_id} successfully deleted")
            return jsonify({"success": True, "message": f"Order with ID {order_id} deleted"}), 200
        else:
            logger.error(f"Failed to delete order with ID {order_id}")
            return jsonify({
                "error": "Order changed state before deletion; refresh before taking further action"
            }), 409
            
    except Exception as e:
        logger.error(f"Error deleting order: {str(e)}")
        logger.error(traceback.format_exc())
        return jsonify({"error": str(e)}), 500

@bp.route('/execute/<int:order_id>', methods=['POST'])
def execute_order(order_id):
    """
    Execute an order by sending it to TWS.
    
    Args:
        order_id (int): ID of the order to execute
        
    Returns:
        JSON response with execution details
    """
    logger.info(f"POST /execute/{order_id} request received")
    
    try:
        # Get the database instance
        db = current_app.config.get('database')
        if not db:
            logger.error("Database not initialized")
            return jsonify({"error": "Database not initialized"}), 500
            
        # Use the options service to execute the order
        body = request.get_json(silent=True) if request.is_json and request.data else {}
        if not isinstance(body, dict):
            return jsonify(error='Invalid execution request.'), 400
        expected = {}
        if 'expected_tif' in body:
            if body['expected_tif'] not in ('DAY', 'GTC'):
                return jsonify(error='Expected time in force must be DAY or GTC.'), 400
            expected['expected_entry_tif'] = body['expected_tif']
        if 'expected_option_session' in body:
            if body['expected_option_session'] not in ('RTH', 'EXTENDED'):
                return jsonify(error='Unknown option trading hours.'), 400
            expected['expected_option_session'] = body['expected_option_session']
        response, status_code = options_service.execute_order(order_id, db, **expected)
        
        # Return the response from the service
        return jsonify(response), status_code
            
    except Exception as e:
        logger.error(f"Error executing order: {str(e)}")
        logger.error(traceback.format_exc())
        return jsonify({"error": str(e)}), 500

@bp.route('/check-orders', methods=['POST'])
def check_orders():
    """
    Check status of pending/processing orders with TWS API and update them in the database.
    
    Returns:
        JSON response with updated orders
    """
    logger.info("POST /check-orders request received")
    
    try:
        # Use the options service to check and update order statuses
        response = options_service.check_pending_orders()
        if response.get('success'):
            payload = request.get_json(silent=True) or {}
            response['orders'] = options_service.get_pending_orders_with_ib(
                force_refresh=bool(payload.get('force_discovery'))
            )
        
        # Return the response from the service
        return jsonify(response), 200
            
    except Exception as e:
        logger.error(f"Error checking orders: {str(e)}")
        logger.error(traceback.format_exc())
        return jsonify({"error": str(e)}), 500

@bp.route('/rollover', methods=['POST'])
def rollover_option():
    """
    Create orders to roll over an option position.
    
    This creates two orders:
    1. Buy order to close the current option position
    2. Sell order to open a new option position
    
    Returns:
        JSON response with created orders
    """
    logger.info("POST /rollover request received")
    
    try:
        # Get order data from request
        rollover_data = request.json
        if not rollover_data:
            return jsonify({"error": "No rollover data provided"}), 400
            
        required_fields = [
            'current_con_id', 'new_strike', 'new_expiration', 'quantity',
            'current_limit_price', 'new_limit_price'
        ]
        for field in required_fields:
            if field not in rollover_data:
                return jsonify({"error": f"Missing required field: {field}"}), 400

        db = current_app.config.get('database') or options_service.db
        buy_order, error_response, status_code = options_service._prepare_close_order_data({
            'con_id': rollover_data['current_con_id'],
            'quantity': rollover_data['quantity'],
            'limit_price': rollover_data['current_limit_price']
        }, db)
        if error_response:
            return jsonify(error_response), status_code

        # Wheel rollovers close short options. A long option needs a different
        # opening-side action and must not be inferred by this endpoint.
        if buy_order['action'] != 'BUY':
            return jsonify({
                'error': 'Rollover is only supported for short option positions'
            }), 409

        buy_order['bid'] = rollover_data.get('current_bid', 0)
        buy_order['ask'] = rollover_data.get('current_ask', 0)
        buy_order['isRollover'] = True

        # The new leg inherits its symbol and option type from the exact held
        # contract validated above, not from browser-supplied metadata.
        sell_order = {
            'ticker': buy_order['ticker'],
            'option_type': buy_order['option_type'],
            'strike': rollover_data['new_strike'],
            'expiration': rollover_data['new_expiration'],
            'action': 'SELL',
            'intent': 'OPEN',
            'account_id': buy_order['account_id'],
            'quantity': rollover_data['quantity'],
            'order_type': 'LIMIT',
            'premium': rollover_data.get('new_limit_price'),
            'bid': rollover_data.get('new_bid', 0),
            'ask': rollover_data.get('new_ask', 0),
            'isRollover': True
        }
        
        try:
            sell_order = options_service.validate_order_data(sell_order)
        except ValueError as error:
            return jsonify({"error": str(error)}), 400

        # Store the two rollover legs in one transaction so a partial pair cannot exist.
        order_ids = db.save_rollover_pair(buy_order, sell_order)
        buy_order_id, sell_order_id = order_ids if len(order_ids) == 2 else (None, None)
        
        if buy_order_id and sell_order_id:
            return jsonify({
                "success": True, 
                "buy_order_id": buy_order_id,
                "sell_order_id": sell_order_id,
                "message": "Rollover orders created successfully"
            }), 201
        existing = db.get_active_close_order(buy_order['con_id'])
        if existing:
            return jsonify({
                "error": "Another active close order already exists for this option position",
                "order_id": existing.get('id')
            }), 409
        return jsonify({"error": "Failed to create one or more rollover orders"}), 500
            
    except Exception as e:
        logger.error(f"Error creating rollover orders: {str(e)}")
        logger.error(traceback.format_exc())
        return jsonify({"error": str(e)}), 500

@bp.route('/cancel/<int:order_id>', methods=['POST'])
def cancel_order(order_id):
    """
    Cancel an order, including those being processed by IBKR.
    
    Args:
        order_id (int): ID of the order to cancel
        
    Returns:
        JSON response with cancellation details
    """
    logger.info(f"POST /cancel/{order_id} request received")
    
    try:
        # Use the options service to cancel the order
        response, status_code = options_service.cancel_order(order_id)
        
        # Return the response from the service
        return jsonify(response), status_code
            
    except Exception as e:
        logger.error(f"Error canceling order: {str(e)}")
        logger.error(traceback.format_exc())
        return jsonify({"error": str(e)}), 500

@bp.route('/order/<int:order_id>/quantity', methods=['PUT'])
def update_order_quantity(order_id):
    """
    Update the quantity of a specific order
    
    Args:
        order_id (int): ID of the order to update
        
    Returns:
        JSON response with success status
    """
    logger.info(f"PUT /order/{order_id}/quantity request received")
    
    try:
        # Get request data
        request_data = request.json
        if not request_data or 'quantity' not in request_data:
            logger.error("Missing quantity in request")
            return jsonify({"error": "Missing quantity in request"}), 400
            
        quantity_value = float(request_data['quantity'])
        max_quantity = int(options_service.config.get('max_order_quantity', 100))
        if not math.isfinite(quantity_value) or not quantity_value.is_integer():
            return jsonify({"error": "Quantity must be a whole number"}), 400
        quantity = int(quantity_value)
        if quantity <= 0 or quantity > max_quantity:
            logger.error(f"Invalid quantity: {quantity}")
            return jsonify({
                "error": f"Quantity must be between 1 and {max_quantity}"
            }), 400
            
        # Get the database instance
        db = current_app.config.get('database')
        if not db:
            logger.error("Database not initialized")
            return jsonify({"error": "Database not initialized"}), 500
            
        # Try to get the order first to ensure it exists
        order = db.get_order(order_id)
        if not order:
            logger.error(f"Order with ID {order_id} not found")
            return jsonify({"error": f"Order with ID {order_id} not found"}), 404
            
        # Check if order is in editable state
        if order['status'] != 'pending':
            logger.error(f"Cannot update quantity for order with status '{order['status']}'")
            return jsonify({"error": f"Cannot update quantity for non-pending orders"}), 400


        if str(order.get('intent', 'OPEN')).upper() == 'CLOSE':
            return jsonify({
                "error": "Close-order quantity is locked; cancel and recreate the order"
            }), 409
            
        # Update the order quantity
        success = db.update_order_quantity(order_id, quantity)
        
        if success:
            logger.info(f"Order with ID {order_id} quantity updated to {quantity}")
            return jsonify({
                "success": True, 
                "message": f"Order quantity updated to {quantity}",
                "order_id": order_id,
                "quantity": quantity
            }), 200
        else:
            logger.error(f"Failed to update quantity for order with ID {order_id}")
            return jsonify({"error": "Failed to update order quantity"}), 500
            
    except ValueError as ve:
        logger.error(f"Invalid quantity value: {str(ve)}")
        return jsonify({"error": "Invalid quantity value"}), 400
    except Exception as e:
        logger.error(f"Error updating order quantity: {str(e)}")
        logger.error(traceback.format_exc())
        return jsonify({"error": str(e)}), 500

@bp.put('/order/<int:order_id>/tif')
def update_pending_option_entry_tif(order_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or any(data.get(key) not in ('DAY', 'GTC') for key in ('expected_tif', 'tif')):
        return jsonify(error='Expected and new time in force must be DAY or GTC.'), 400
    account = options_service.config.get('account_id', '')
    db = current_app.config['database']
    if not account or not db.update_pending_option_entry_tif(order_id, account, data['expected_tif'], data['tif']):
        return jsonify(error='Draft changed or is no longer editable. Refresh Orders.'), 409
    return jsonify(success=True, tif=data['tif'], message='Draft time in force saved.')


@bp.route('/order/<int:order_id>/premium', methods=['PUT'])
def update_order_premium(order_id):
    """Update a staged order's per-share limit price before IB submission."""
    try:
        request_data = request.get_json(silent=True) or {}
        if 'premium' not in request_data:
            return jsonify({"error": "Missing limit price"}), 400

        db = current_app.config.get('database')
        if not db:
            return jsonify({"error": "Database not initialized"}), 500

        order = db.get_order(order_id)
        if not order:
            return jsonify({"error": f"Order with ID {order_id} not found"}), 404
        if order.get('status') != 'pending' or order.get('executed'):
            return jsonify({
                "error": "Limit price can only be changed before the order is sent to IB"
            }), 409

        try:
            normalized_order = options_service.validate_order_data({
                **order,
                'premium': request_data['premium']
            })
        except ValueError as error:
            return jsonify({"error": str(error)}), 400

        premium = normalized_order['premium']
        if not db.update_order_premium(order_id, premium):
            return jsonify({
                "error": "Order changed state before the new limit price was saved"
            }), 409

        return jsonify({
            "success": True,
            "message": f"Limit price updated to {premium:.2f}",
            "order_id": order_id,
            "premium": premium
        }), 200
    except Exception as e:
        logger.error(f"Error updating order limit price: {str(e)}")
        logger.error(traceback.format_exc())
        return jsonify({"error": str(e)}), 500

@bp.route('/expirations', methods=['GET'])
def get_option_expirations():
    """
    Get available expiration dates for options of a given ticker.
    
    Query parameters:
        ticker (str): The ticker symbol (e.g., 'NVDA')
        
    Returns:
        JSON response with a list of available expiration dates
    """
    logger.info("GET /expirations request received")
    
    try:
        # Get ticker from request
        ticker = request.args.get('ticker')
        if not ticker:
            return jsonify({"error": "No ticker provided"}), 400
            
        # Call the service method to get option expirations
        result = options_service.get_option_expirations(ticker)
        
        # Check if there was an error
        if "error" in result:
            error_message = result["error"]
            logger.error(f"Error getting expirations for {ticker}: {error_message}")
            return jsonify({"error": error_message}), 404
            
        # Return successful response
        return jsonify(result)
            
    except Exception as e:
        logger.error(f"Error getting option expirations for {request.args.get('ticker', 'unknown')}: {str(e)}")
        logger.error(traceback.format_exc())
        return jsonify({"error": str(e)}), 500
       


@bp.route('/order/<int:order_id>/amend', methods=['PUT'])
def amend_working_order(order_id):
    response, status = options_service.amend_order(order_id, request.get_json(silent=True))
    return jsonify(response), status


@bp.get('/entry-margin')
def entry_margin():
    """Explicit on-demand estimate, serialized with other IB reads; never stage/execute."""
    try:
        from api.services.entry_margin import estimate_put_margin
        conn = options_service._ensure_connection()
        if not conn:
            return jsonify(error='IB connection unavailable'), 503
        payload = estimate_put_margin(conn, request.args.get('ticker', ''), request.args.get('expiration', ''),
                                      request.args.get('strike'), request.args.get('quantity'), request.args.get('price'))
        response = jsonify(payload)
        response.headers['Cache-Control'] = 'no-store'
        return response
    except ValueError as error:
        return jsonify(error=str(error)), 422
    except Exception:
        logger.exception('Entry margin estimate unavailable')
        return jsonify(error='Margin estimate unavailable; no order was submitted'), 503
