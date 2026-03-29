# GRID BOT v18.1 - "Symmetrical Logic" with Centralized Logging
#
# KEY CHANGES:
# 1.  [Centralized Logging] Bot now writes its profit log to a central, protected directory
#     (~/TradingSystem/logs/sol_gate_profit.log) to prevent data loss on bot reset.
# 2.  All other logic from v18.1 ("Symmetrical Logic") is preserved.

import ccxt
import time
import configparser
import logging
import json
import os
from decimal import Decimal, getcontext, InvalidOperation
from datetime import date, datetime, timezone
from typing import Dict, Any, List, Optional, Union
from dataclasses import dataclass, field, asdict

# --- Глобальная конфигурация ---
getcontext().prec = 28

# --- НАЧАЛО ИЗМЕНЕНИЯ: ЦЕНТРАЛИЗОВАННОЕ ЛОГИРОВАНИЕ ---
# Указываем полный путь к централизованному лог-файлу
log_file_path = os.path.expanduser('~/TradingSystem/logs/sol_gate_profit.log')

# Создаем папку logs в ~/TradingSystem, если она еще не существует.
os.makedirs(os.path.dirname(log_file_path), exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        # Теперь лог пишется в безопасное место
        logging.FileHandler(log_file_path, mode='a', encoding='utf-8'),
        logging.StreamHandler()
    ]
)
# --- КОНЕЦ ИЗМЕНЕНИЯ ---


# --- Модели данных (Dataclasses) ---
@dataclass
class SellPart:
    price: Decimal
    amount: Decimal
    status: str = 'pending'  # pending, sold

@dataclass
class GridLevelCard:
    """Карточка-намерение, представляющая ЖЕЛАНИЕ купить на определенном уровне сетки."""
    buy_order_id: str
    grid_level: Decimal

@dataclass
class GridCell:
    """Полноценная торговая ячейка, созданная после успешной покупки."""
    id: str
    grid_level: Decimal
    buy_price: Decimal
    total_amount: Decimal
    sell_cascade: List[SellPart] = field(default_factory=list)
    needs_refill: bool = False
    amount_to_refill: Decimal = Decimal('0')
    active_sell_order_id: Optional[str] = None
    active_refill_order_id: Optional[str] = None

    @property
    def remaining_amount(self) -> Decimal:
        sold_amount = sum(part.amount for part in self.sell_cascade if part.status == 'sold')
        return self.total_amount - sold_amount

    def get_next_pending_sell(self) -> Optional[SellPart]:
        for part in self.sell_cascade:
            if part.status == 'pending':
                return part
        return None

    def is_fully_sold(self) -> bool:
        return self.get_next_pending_sell() is None

@dataclass
class BotState:
    """Состояние бота."""
    level_cards: List[GridLevelCard] = field(default_factory=list)
    active_cells: List[GridCell] = field(default_factory=list)
    open_orders: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    daily_profit: Decimal = Decimal('0.0')
    total_profit: Decimal = Decimal('0.0')
    today_date: str = str(date.today())


class GridBot:
    STATE_FILE = 'grid_bot_v18_state.json'

    def __init__(self, config_path: str):
        logging.info("Initializing bot v18.1 'Symmetrical Logic' with Centralized Logging...")
        self.config = self._load_config(config_path)
        self.exchange = self._connect_to_exchange()
        self.market = self.exchange.market(self.config['pair'])
        self.base_currency = self.market['base']
        self.quote_currency = self.market['quote']
        self.fee_rate = self._fetch_fee_rate()
        self.state = self._load_state()
        logging.info(f"✅ Бот успешно инициализирован для пары {self.config['pair']} на Gate.io.")
        logging.info(f"✅ Логи о прибыли будут сохраняться в: {log_file_path}")


    def _load_config(self, config_path: str) -> Dict[str, Any]:
        parser = configparser.ConfigParser()
        parser.read(config_path, encoding='utf-8')
        try:
            settings = parser['settings']
            config_data = {
                'api_key': parser['api_keys']['gate_api_key'],
                'api_secret': parser['api_keys']['gate_api_secret'],
                'pair': settings['trading_pair'],
                'order_size_usd': Decimal(settings['order_size_usd']),
                'grid_step_percent': Decimal(settings['grid_step_percent']),
                'min_price_distance': Decimal(settings['min_price_distance']),
                'sell_cascade_start_percent': Decimal(settings['sell_cascade_start_step_percent']),
                'sell_cascade_step_multiplier': Decimal(settings['sell_cascade_step_multiplier']),
                'sell_cascade_vol_distr': [Decimal(v.strip()) for v in settings['sell_cascade_volume_distribution'].split(',')],
                'sell_radar_percent': Decimal(settings['sell_radar_percent']),
                'min_order_size_usd': Decimal(settings['min_order_size_usd']),
                'buy_tail_cleanup_multiplier': Decimal(settings['buy_tail_cleanup_multiplier']),
                'sell_tail_cleanup_multiplier': Decimal(settings['sell_tail_cleanup_multiplier']),
                'refill_radar_percent': Decimal(settings['refill_radar_percent']),
                'loop_delay': int(settings['loop_delay_seconds'])
            }
            cleanup_check = config_data['buy_tail_cleanup_multiplier'] * config_data['grid_step_percent']
            if config_data['refill_radar_percent'] >= cleanup_check:
                logging.critical(f"❌ КРИТИЧЕСКАЯ ОШИБКА КОНФИГУРАЦИИ: 'refill_radar_percent' ({config_data['refill_radar_percent']}) должен быть СТРОГО МЕНЬШЕ чем (buy_tail_cleanup_multiplier * grid_step_percent), что равно ({cleanup_check}).")
                raise ValueError("Неверная конфигурация радара и очистки.")
            return config_data
        except (KeyError, ValueError) as e:
            logging.critical(f"❌ КРИТИЧЕСКАЯ ОШИБКА: Неверный или отсутствующий параметр в config.ini: {e}")
            raise

    def _connect_to_exchange(self) -> ccxt.Exchange:
        try:
            exchange = ccxt.gateio({'apiKey': self.config['api_key'], 'secret': self.config['api_secret'], 'options': {'defaultType': 'spot'}})
            exchange.load_markets(True)
            return exchange
        except Exception as e:
            logging.critical(f"❌ Не удалось подключиться к бирже: {e}")
            raise

    def _fetch_fee_rate(self) -> Decimal:
        try:
            fees = self.exchange.fetch_trading_fees()
            return Decimal(str(fees[self.config['pair']]['taker']))
        except Exception:
            logging.warning("⚠️ Не удалось получить комиссию, используется значение по умолчанию 0.2%")
            return Decimal('0.002')

    def _save_state(self):
        try:
            data_to_save = asdict(self.state)
            def decimal_default(obj):
                if isinstance(obj, Decimal): return str(obj)
                raise TypeError
            with open(self.STATE_FILE, 'w', encoding='utf-8') as f:
                json.dump(data_to_save, f, indent=4, default=decimal_default)
        except Exception as e:
            logging.error(f"❌ Не удалось сохранить состояние: {e}", exc_info=True)

    def _load_state(self) -> BotState:
        if not os.path.exists(self.STATE_FILE):
            return BotState()
        try:
            with open(self.STATE_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)

            def hydrate_dataclass(data_list, target_class):
                hydrated_list = []
                if not data_list: return hydrated_list
                for item_data in data_list:
                    for field_name in ['grid_level', 'buy_price', 'total_amount', 'amount_to_refill', 'price', 'amount']:
                        if field_name in item_data and isinstance(item_data[field_name], (str, int, float)):
                            try:
                                item_data[field_name] = Decimal(str(item_data[field_name]))
                            except InvalidOperation:
                                logging.warning(f"Не удалось конвертировать поле '{field_name}' со значением '{item_data[field_name]}' в Decimal. Пропуск.")
                                pass
                    
                    if 'sell_cascade' in item_data and item_data['sell_cascade']:
                        item_data['sell_cascade'] = hydrate_dataclass(item_data['sell_cascade'], SellPart)
                    
                    hydrated_list.append(target_class(**item_data))
                return hydrated_list

            return BotState(
                level_cards=hydrate_dataclass(data.get('level_cards', []), GridLevelCard),
                active_cells=hydrate_dataclass(data.get('active_cells', []), GridCell),
                open_orders=data.get('open_orders', {}),
                daily_profit=Decimal(str(data.get('daily_profit', '0.0'))),
                total_profit=Decimal(str(data.get('total_profit', '0.0'))),
                today_date=data.get('today_date', str(date.today()))
            )
        except Exception as e:
            logging.error(f"⚠️ Ошибка чтения файла состояния: {e}. Начинаем с чистого листа.", exc_info=True)
            if os.path.exists(self.STATE_FILE):
                os.rename(self.STATE_FILE, self.STATE_FILE + f'.error_{int(time.time())}')
            return BotState()

    def run(self):
        self._reconcile_state_on_startup()
        logging.info("="*50)
        logging.info(f"🚀 Запуск основного цикла бота v18.1 'Symmetrical Logic'...")
        logging.info("="*50)

        while True:
            try:
                self._process_daily_profit_report()
                current_price = Decimal(self.exchange.fetch_ticker(self.config['pair'])['last'])

                logging.info(
                    f"📊 Цена: {current_price:.4f} | "
                    f"Намерений: {len(self.state.level_cards)} | "
                    f"Ячеек: {len(self.state.active_cells)} | "
                    f"Ордеров: {len(self.state.open_orders)}"
                )

                if self._process_fills():
                    logging.info("🔄 Обнаружены исполненные ордера. Немедленный перезапуск цикла.")
                    self._save_state()
                    time.sleep(1)
                    continue

                self._cleanup_tail_orders(current_price)
                self._manage_orders(current_price)
                self._place_grid_orders(current_price)
                self._save_state()

            except ccxt.NetworkError as e:
                logging.warning(f"🌐 Ошибка сети: {e}. Повторная попытка через {self.config['loop_delay']}с.")
            except ccxt.ExchangeError as e:
                logging.error(f"🏦 Ошибка биржи: {e}. Повторная попытка через {self.config['loop_delay']}с.")
            except Exception as e:
                logging.critical(f"❌ Неизвестная критическая ошибка в основном цикле: {e}", exc_info=True)

            logging.info(f"⏳ Цикл завершен. Пауза на {self.config['loop_delay']} секунд...")
            time.sleep(self.config['loop_delay'])

    def _reconcile_state_on_startup(self):
        logging.info("🔬 Запуск полной двусторонней сверки состояния...")
        try:
            open_orders_on_exchange = self.exchange.fetch_open_orders(self.config['pair'])
            exchange_order_ids = {o['id'] for o in open_orders_on_exchange}

            for order_id in list(self.state.open_orders.keys()):
                if order_id not in exchange_order_ids:
                    logging.warning(f"🧹 Ордер-призрак {order_id} найден в состоянии, но не на бирже. Очистка.")
                    order_data = self.state.open_orders.pop(order_id)
                    order_type = order_data.get('type')
                    if order_type == 'grid_buy':
                        card = next((c for c in self.state.level_cards if c.buy_order_id == order_id), None)
                        if card: self.state.level_cards.remove(card)
                    elif order_type == 'sell':
                        cell = next((c for c in self.state.active_cells if c.active_sell_order_id == order_id), None)
                        if cell: cell.active_sell_order_id = None
                    elif order_type == 'refill_buy':
                        cell = next((c for c in self.state.active_cells if c.active_refill_order_id == order_id), None)
                        if cell: cell.active_refill_order_id = None

            for order in open_orders_on_exchange:
                order_id = order['id']
                if order_id not in self.state.open_orders:
                    logging.warning(f"🔍 Найден неизвестный ордер {order_id} на бирже. Отмена в целях безопасности.")
                    self._cancel_order(order_id, None)

            self._save_state()
            logging.info("✅ Сверка состояния завершена.")
        except Exception as e:
            logging.error(f"❌ Ошибка во время сверки состояния: {e}", exc_info=True)

    def _process_fills(self) -> bool:
        filled_order_detected = False
        for order_id, order_data in list(self.state.open_orders.items()):
            try:
                order_info = self.exchange.fetch_order(order_id, self.config['pair'])
                if order_info['status'] == 'closed':
                    filled_amount = Decimal(str(order_info.get('filled', '0')))
                    if filled_amount > 0:
                        logging.info(f"ИСПОЛНЕН ОРДЕР: ID {order_id}, Тип: {order_data.get('type')}")
                        if order_data['type'] == 'grid_buy': self._process_grid_buy_fill(order_info)
                        elif order_data['type'] == 'refill_buy': self._process_refill_fill(order_info)
                        elif order_data['type'] == 'sell': self._process_sell_fill(order_info)
                        filled_order_detected = True
                    else:
                        logging.info(f"Ордер {order_id} был отменен или закрыт без исполнения. Удаление.")
                        self.state.open_orders.pop(order_id, None)

            except ccxt.OrderNotFound:
                logging.warning(f"Ордер {order_id} не найден на бирже. Удаление из состояния.")
                self.state.open_orders.pop(order_id, None)
            except Exception as e:
                logging.error(f"⚠️ Ошибка проверки ордера {order_id}: {e}")
        return filled_order_detected

    def _process_grid_buy_fill(self, order_info: Dict):
        order_id = order_info['id']
        card = next((c for c in self.state.level_cards if c.buy_order_id == order_id), None)
        self.state.open_orders.pop(order_id, None)
        if not card:
            logging.warning(f"🤷‍♂️ Исполненный ордер на покупку {order_id} не имеет соответствующей карточки-намерения. Игнорирование.")
            return

        amount = Decimal(str(order_info['filled']))
        avg_price = Decimal(str(order_info.get('average', order_info.get('price'))))
        
        new_cell = GridCell(
            id=order_id, grid_level=card.grid_level,
            buy_price=avg_price, total_amount=amount
        )
        new_cell.sell_cascade = self._generate_sell_cascade(new_cell)
        self.state.active_cells.append(new_cell)
        logging.info(f"🐣 Карточка {card.buy_order_id} превратилась в ячейку. Цена: {avg_price:.4f}, Объем: {amount}.")
        self.state.level_cards.remove(card)

    def _process_refill_fill(self, order_info: Dict):
        order_id = order_info['id']
        cell = next((c for c in self.state.active_cells if c.active_refill_order_id == order_id), None)
        self.state.open_orders.pop(order_id, None)

        if not cell:
            logging.warning(f"🤷‍♂️ Исполненный ордер на дозаправку {order_id} не имеет родительской ячейки.")
            return

        if cell.active_sell_order_id:
            logging.info(f"⚔️ OCO: Дозаправка для ячейки {cell.id} исполнена. Отмена связанного ордера на продажу {cell.active_sell_order_id}.")
            self._cancel_order(cell.active_sell_order_id, cell)
        
        logging.info(f"✅ Дозаправка для ячейки {cell.id} выполнена.")
        cell.needs_refill = False
        cell.amount_to_refill = Decimal('0')
        cell.active_refill_order_id = None
        cell.sell_cascade = self._generate_sell_cascade(cell)
        logging.info(f"🔄 Ячейка {cell.id} переродилась. Каскад продаж сброшен.")

    def _process_sell_fill(self, order_info: Dict):
        order_id = order_info['id']
        cell = next((c for c in self.state.active_cells if c.active_sell_order_id == order_id), None)
        order_data = self.state.open_orders.pop(order_id, {})
        if not cell: 
            logging.warning(f"Не удалось найти ячейку для исполненного ордера на ПРОДАЖУ {order_id}.")
            return

        if cell.active_refill_order_id:
            logging.info(f"⚔️ OCO: Продажа для ячейки {cell.id} исполнена. Отмена связанного ордера на дозаправку {cell.active_refill_order_id}.")
            self._cancel_order(cell.active_refill_order_id, cell)

        part_index = order_data.get('part_index')
        if part_index is None or part_index >= len(cell.sell_cascade):
             logging.error(f"Неверный индекс части для ордера {order_id} и ячейки {cell.id}.")
             cell.active_sell_order_id = None
             return

        part = cell.sell_cascade[part_index]
        if part.status == 'sold':
            logging.info(f"Часть {part_index} ячейки {cell.id} уже была обработана. Пропуск.")
            cell.active_sell_order_id = None
            return

        actual_sell_price = Decimal(str(order_info.get('average', order_info.get('price'))))
        net_profit = (actual_sell_price - cell.buy_price) * part.amount
        commission = (actual_sell_price * part.amount + cell.buy_price * part.amount) * self.fee_rate
        net_profit -= commission
        
        self.state.daily_profit += net_profit
        self.state.total_profit += net_profit
        # Эта строка теперь будет писаться в центральный лог-файл
        logging.info(f"💰 ПРИБЫЛЬ ЗАФИКСИРОВАНА: +{net_profit:.4f} {self.quote_currency} из ячейки (ID: {cell.id})")
        
        part.status = 'sold'
        cell.needs_refill = True
        cell.amount_to_refill += part.amount
        cell.active_sell_order_id = None
        
        if cell.is_fully_sold():
            logging.info(f"✅ Ячейка {cell.id} полностью завершила свой каскад продаж. Теперь она будет только пытаться дозаправиться.")

    def _cancel_order(self, order_id: str, linked_object: Union[GridCell, GridLevelCard, None]):
        try:
            self.exchange.cancel_order(order_id, self.config['pair'])
            logging.info(f"Ордер {order_id} успешно отменен на бирже.")
        except ccxt.OrderNotFound:
            logging.warning(f"Ордер {order_id} больше не существует на бирже при попытке отмены.")
        except Exception as e:
            logging.error(f"⚠️ Не удалось отменить ордер {order_id}: {e}")
        finally:
            self.state.open_orders.pop(order_id, None)
            if isinstance(linked_object, GridCell):
                if linked_object.active_sell_order_id == order_id:
                    linked_object.active_sell_order_id = None
                elif linked_object.active_refill_order_id == order_id:
                    linked_object.active_refill_order_id = None
            elif isinstance(linked_object, GridLevelCard):
                if linked_object.buy_order_id == order_id:
                    if linked_object in self.state.level_cards:
                         self.state.level_cards.remove(linked_object)
                    logging.info(f"💥 Карточка-намерение для отмененного ордера {order_id} уничтожена.")
    
    def _manage_orders(self, current_price: Decimal):
        """ Управляет ордерами на продажу и дозаправку с исправленной логикой. """
        for cell in self.state.active_cells:
            # Случай 1: Ячейка полностью укомплектована, не требует дозаправки. Управляем только продажами.
            if not cell.needs_refill:
                if not cell.active_sell_order_id:
                    next_part = cell.get_next_pending_sell()
                    if next_part:
                        target_price = next_part.price
                        radar_dist = target_price * (self.config['sell_radar_percent'] / 100)
                        if (target_price - radar_dist) <= current_price:
                            part_index = cell.sell_cascade.index(next_part)
                            logging.info(f"🎯 Радар продаж активирован для ячейки {cell.id}, цель: {target_price:.4f}")
                            order_id = self._place_order('sell', next_part.amount, target_price, {'type': 'sell', 'part_index': part_index})
                            if order_id:
                                cell.active_sell_order_id = order_id
                                time.sleep(1)
            
            # Случай 2: Ячейка частично продана. Атомарно управляем OCO-ордерами.
            else:
                sell_order_id = None # Для отката в случае сбоя
                # --- Управление продающей частью OCO ---
                if not cell.active_sell_order_id and not cell.is_fully_sold():
                    next_part = cell.get_next_pending_sell()
                    if next_part:
                        part_index = cell.sell_cascade.index(next_part)
                        logging.info(f"⚔️ OCO-ПРОДАЖА: Размещение части ПРОДАЖИ для ячейки {cell.id} по {next_part.price:.4f}")
                        sell_order_id = self._place_order('sell', next_part.amount, next_part.price, {'type': 'sell', 'part_index': part_index})
                        if sell_order_id:
                            cell.active_sell_order_id = sell_order_id
                            time.sleep(1)

                # --- Управление дозаправляющей частью OCO с "Радаром Дозаправки" ---
                if not cell.active_refill_order_id and cell.amount_to_refill > 0:
                    refill_price = cell.buy_price
                    
                    # [FIX v18.1] Логика Радара Дозаправки, симметричная логике очистки
                    radar_threshold = refill_price * (self.config['refill_radar_percent'] / 100)
                    
                    if (current_price - refill_price) < radar_threshold:
                        logging.info(f"📡 Радар Дозаправки АКТИВИРОВАН для ячейки {cell.id}. Цена ({current_price:.4f}) в пределах досягаемости от {refill_price:.4f}.")
                        logging.info(f"⚔️ OCO-ДОЗАПРАВКА: Размещение части ДОЗАПРАВКИ для ячейки {cell.id} по цене ее создания {refill_price:.4f}")
                        try:
                            refill_order_id = self._place_order('buy', cell.amount_to_refill, refill_price, {'type': 'refill_buy'})
                            if refill_order_id:
                                cell.active_refill_order_id = refill_order_id
                                time.sleep(1)
                            elif sell_order_id:
                                raise Exception("Размещение дозаправки не удалось, необходимо откатить ордер на продажу.")
                        except Exception as e:
                            logging.error(f"❌ OCO-ДОЗАПРАВКА для ячейки {cell.id} не удалась: {e}. Откат части ПРОДАЖИ.")
                            if sell_order_id:
                                logging.warning(f"ОТКАТ: Отмена только что размещенного ордера на продажу {sell_order_id} для ячейки {cell.id}")
                                self._cancel_order(sell_order_id, cell)
                    else:
                        logging.debug(f"📡 Радар Дозаправки НЕ АКТИВИРОВАН для ячейки {cell.id}. Цена ({current_price:.4f}) слишком далека от {refill_price:.4f}.")


    def _cleanup_tail_orders(self, current_price: Decimal):
        """
        [FIX v18.1] Умная очистка "хвостов" с симметричной логикой.
        """
        for order_id, order_data in list(self.state.open_orders.items()):
            order_price = Decimal(order_data['price'])
            order_type = order_data.get('type')
            
            # --- Логика для ордеров на ПОКУПКУ (grid_buy, refill_buy) ---
            if order_type in ('grid_buy', 'refill_buy'):
                # [FIX v18.1] Симметричная логика очистки: порог считается от цены ордера
                cleanup_threshold = order_price * (self.config['buy_tail_cleanup_multiplier'] * self.config['grid_step_percent'] / 100)
                if current_price - order_price > cleanup_threshold:
                    logging.warning(f"🗑️ ЧИСТКА ХВОСТОВ ({order_type.upper()}): Отмена далекого ордера {order_id} по цене {order_price}")
                    
                    if order_type == 'grid_buy':
                        linked_obj = next((c for c in self.state.level_cards if c.buy_order_id == order_id), None)
                        if linked_obj: self._cancel_order(order_id, linked_obj)

                    elif order_type == 'refill_buy':
                        cell = next((c for c in self.state.active_cells if c.active_refill_order_id == order_id), None)
                        if cell:
                            if cell.active_sell_order_id:
                                logging.warning(f"🗑️ OCO-ЧИСТКА: Отмена связанного ордера на ПРОДАЖУ {cell.active_sell_order_id}")
                                self._cancel_order(cell.active_sell_order_id, cell)
                            self._cancel_order(order_id, cell)
            
            # --- Логика для ордеров на ПРОДАЖУ ---
            elif order_type == 'sell':
                # [FIX v18.1] Симметричная логика очистки: порог считается от цены ордера
                cleanup_threshold = order_price * (self.config['sell_tail_cleanup_multiplier'] * self.config['grid_step_percent'] / 100)
                if order_price - current_price > cleanup_threshold:
                    logging.warning(f"🗑️ ЧИСТКА ХВОСТОВ (SELL): Отмена далекого ордера {order_id} по цене {order_price}")
                    cell = next((c for c in self.state.active_cells if c.active_sell_order_id == order_id), None)
                    if cell:
                        if cell.active_refill_order_id:
                            logging.warning(f"🗑️ OCO-ЧИСТКА: Отмена связанного ордера на ДОЗАПРАВКУ {cell.active_refill_order_id}")
                            self._cancel_order(cell.active_refill_order_id, cell)
                        self._cancel_order(order_id, cell)

    def _place_grid_orders(self, current_price: Decimal):
        """ Размещает ордера сетки только после успешного вызова API. """
        step = self.config['grid_step_percent'] / 100
        targets = [
            {'direction': 'ниже', 'price': current_price * (Decimal('1') - step)},
            {'direction': 'выше', 'price': current_price * (Decimal('1') + step)}
        ]
        
        known_levels = {c.grid_level for c in self.state.active_cells}
        known_levels.update({card.grid_level for card in self.state.level_cards})

        for target in targets:
            target_price = target['price']
            is_far_enough = all(abs(target_price - p) / p * 100 >= self.config['min_price_distance'] for p in known_levels) if known_levels else True

            if is_far_enough:
                logging.info(f"Ищем новую позицию для ячейки ({target['direction']}). Цель: {target_price:.4f}")
                amount = self.config['order_size_usd'] / target_price
                
                order_id = self._place_order('buy', amount, target_price, {'type': 'grid_buy'})
                
                if order_id:
                    new_card = GridLevelCard(buy_order_id=order_id, grid_level=target_price)
                    self.state.level_cards.append(new_card)
                    logging.info(f"📇 Карточка-намерение создана и привязана к ордеру {order_id} на уровне {target_price:.4f}")
                    time.sleep(1)
                else:
                    logging.error(f"Не удалось разместить ордер сетки по {target_price:.4f}, карточка-намерение не создана.")

    def _place_order(self, side: str, amount: Decimal, price: Decimal, params: Dict) -> Optional[str]:
        if amount * price < self.config['min_order_size_usd']:
            logging.warning(f"Размер ордера слишком мал для {side} {amount} по {price}. Пропуск.")
            return None
        try:
            precise_amount = self.exchange.amount_to_precision(self.config['pair'], float(amount))
            precise_price = self.exchange.price_to_precision(self.config['pair'], float(price))
            order = self.exchange.create_limit_order(self.config['pair'], side, precise_amount, precise_price)
            order_id = order['id']
            logging.info(f"✅ РАЗМЕЩЕН ({params.get('type')}): {side} ордер {order_id} на {precise_amount} @ {precise_price}")
            params.update({'price': str(price), 'amount': str(amount)})
            self.state.open_orders[order_id] = params
            return order_id
        except Exception as e:
            logging.error(f"❌ Не удалось разместить {side} ордер по {price}: {e}")
            return None

    def _generate_sell_cascade(self, cell: GridCell) -> List[SellPart]:
        cascade, amount_distributed = [], Decimal('0')
        current_step_percent = self.config['sell_cascade_start_percent']
        last_sell_price = cell.buy_price
        vol_distr = self.config['sell_cascade_vol_distr']
        
        for i, vol_percent in enumerate(vol_distr):
            if amount_distributed >= cell.total_amount: break
            if i == len(vol_distr) - 1:
                amount_to_sell = cell.total_amount - amount_distributed
            else:
                amount_to_sell = cell.total_amount * (vol_percent / 100)

            if amount_to_sell * last_sell_price < self.config['min_order_size_usd'] and i != 0:
                if cascade:
                    cascade[-1].amount += amount_to_sell
                    amount_distributed += amount_to_sell
                continue
            
            if amount_to_sell <= 0: continue

            sell_price = last_sell_price * (Decimal('1') + current_step_percent / 100)
            cascade.append(SellPart(price=sell_price, amount=amount_to_sell))
            amount_distributed += amount_to_sell
            last_sell_price = sell_price
            current_step_percent *= self.config['sell_cascade_step_multiplier']
        return cascade

    def _process_daily_profit_report(self):
        today_str = str(date.today())
        if self.state.today_date != today_str:
            logging.info("-" * 50)
            logging.info(f"💰 ОТЧЕТ ЗА {self.state.today_date} | ДНЕВНАЯ ПРИБЫЛЬ: +{self.state.daily_profit:.4f} {self.quote_currency}")
            self.state.daily_profit = Decimal('0.0')
            self.state.today_date = today_str
            logging.info(f"💰💰💰 ОБЩАЯ НАКОПЛЕННАЯ ПРИБЫЛЬ: {self.state.total_profit:.4f} {self.quote_currency}")
            self._save_state()

if __name__ == '__main__':
    try:
        bot = GridBot(config_path='config.ini')
        bot.run()
    except FileNotFoundError:
        logging.critical("❌ ОШИБКА: Файл 'config.ini' не найден.")
    except (ValueError, KeyError) as e:
        logging.critical(f"❌ ОШИБКА в файле конфигурации: {e}")
    except ccxt.AuthenticationError:
        logging.critical("❌ Ошибка аутентификации. Пожалуйста, проверьте ваши API ключи в 'config.ini'.")
    except ccxt.BaseError as e:
        logging.critical(f"❌ Ошибка биржи при запуске: {e}")
    except KeyboardInterrupt:
        logging.info("🤖 Бот остановлен пользователем.")
    except Exception as e:
        logging.critical(f"❌ Непредвиденная ошибка остановила бота: {e}", exc_info=True)
