"""Бот-ассистент присылает в VK статусы домашних работ Практикума."""
import contextlib
import logging
import os
import sys
import time
from http import HTTPStatus

import requests
import vk_api
from dotenv import load_dotenv
from vk_api.utils import get_random_id

load_dotenv()

PRACTICUM_TOKEN = os.getenv('PRACTICUM_TOKEN')
VK_TOKEN = os.getenv('VK_TOKEN')
VK_USER_ID = os.getenv('VK_USER_ID')

RETRY_PERIOD = 600
REQUEST_TIMEOUT = 10
ENDPOINT = 'https://practicum.yandex.ru/api/user_api/homework_statuses/'
HEADERS = {'Authorization': f'OAuth {PRACTICUM_TOKEN}'}

HOMEWORK_VERDICTS = {
    'approved': 'Работа проверена: ревьюеру всё понравилось. Ура!',
    'reviewing': 'Работа взята на проверку ревьюером.',
    'rejected': 'Работа проверена: у ревьюера есть замечания.'
}


def check_tokens():
    """Проверяет доступность переменных окружения.

    Возвращает True, если все три переменные доступны,
    иначе — False.
    """
    return all([PRACTICUM_TOKEN, VK_TOKEN, VK_USER_ID])


def send_message(vk, message):
    """Отправляет сообщение в VK-чат, определённый VK_USER_ID.

    Принимает экземпляр класса vk и строку с текстом сообщения.
    Возвращает True при удачной отправке, False при сбое.
    """
    try:
        vk.messages.send(
            user_id=int(VK_USER_ID),
            message=message,
            random_id=get_random_id(),
        )
    except Exception as error:
        logging.error(f'Сбой при отправке сообщения в VK: {error}')
        return False
    logging.debug('Бот отправил сообщение: %s', message)
    return True


def get_api_answer(timestamp):
    """Делает запрос к эндпоинту API-сервиса Практикума.

    Принимает временную метку from_date. В случае успешного запроса
    возвращает ответ API, приведённый к типам данных Python.
    """
    payload = {'from_date': timestamp}
    try:
        response = requests.get(
            ENDPOINT,
            headers=HEADERS,
            params=payload,
            timeout=REQUEST_TIMEOUT,
        )
        if response.status_code != HTTPStatus.OK:
            raise ConnectionError(
                f'Эндпоинт недоступен. Код ответа: {response.status_code}. '
                f'Текст ответа: {response.text[:300]}.'
            )
        return response.json()
    except requests.exceptions.JSONDecodeError as error:
        raise ConnectionError(
            f'Не удалось декодировать ответ API в JSON: {error}'
        )
    except requests.RequestException as error:
        raise ConnectionError(f'Ошибка при запросе к эндпоинту: {error}')


def check_response(response):
    """Проверяет ответ API на соответствие документации.

    Проверяет наличие и тип ключей homeworks и current_date.
    В случае успеха возвращает список домашних работ.
    """
    if not isinstance(response, dict):
        raise TypeError('Ответ API должен быть словарём.')
    if 'homeworks' not in response or 'current_date' not in response:
        raise KeyError(
            'В ответе API отсутствуют ожидаемые ключи.'
        )
    homeworks = response['homeworks']
    if not isinstance(homeworks, list):
        raise TypeError('Домашние работы должны быть списком.')
    return homeworks


def parse_status(homework):
    """Извлекает статус конкретной домашней работы.

    Принимает один элемент списка домашних работ.
    Возвращает подготовленную для отправки в VK строку с вердиктом
    из HOMEWORK_VERDICTS, иначе — вызывает исключение ValueError.
    """
    if 'homework_name' not in homework:
        raise KeyError('В домашней работе нет ключа homework_name.')
    homework_name = homework['homework_name']
    if 'status' not in homework:
        raise KeyError('В домашней работе нет ключа status.')
    status = homework['status']
    if status not in HOMEWORK_VERDICTS:
        raise ValueError(
            f'Неизвестный статус домашней работы: {status}'
        )
    verdict = HOMEWORK_VERDICTS[status]
    return f'Изменился статус проверки работы "{homework_name}". {verdict}'


def process_homeworks(vk, homeworks, response, timestamp, sent_statuses):
    """Разбирает список работ и отправляет сообщения об изменениях."""
    for homework in homeworks:
        try:
            message = parse_status(homework)
        except (KeyError, ValueError) as error:
            logging.error(f'Сбой при разборе статуса: {error}')
            continue
        name = homework['homework_name']
        if sent_statuses.get(name) == homework['status']:
            continue
        if send_message(vk, message):
            sent_statuses[name] = homework['status']
    return response.get('current_date', timestamp)


def main():
    """Основная логика работы бота.

    Пререквизиты: переменные окружения, создаёт VK-сессию,
    затем в бесконечном цикле делает запрос к API, проверяет ответ,
    при наличии обновлений отправляет статус работы в VK
    и ждёт RETRY_PERIOD секунд до следующей проверки.
    """
    logging.basicConfig(
        level=logging.DEBUG,
        format='%(asctime)s, %(levelname)s, %(message)s',
        stream=sys.stdout,
    )
    if not check_tokens():
        missing = ', '.join(
            name
            for name, value in (
                ('PRACTICUM_TOKEN', PRACTICUM_TOKEN),
                ('VK_TOKEN', VK_TOKEN),
                ('VK_USER_ID', VK_USER_ID),
            )
            if not value
        )
        message = f'Отсутствуют обязательные переменные окружения: {missing}'
        logging.critical(message)
        sys.exit(message)
    try:
        vk_session = vk_api.VkApi(token=VK_TOKEN)
        vk = vk_session.get_api()
    except Exception as error:
        logging.critical(
            f'Не удалось создать VK-сессию: {error}'
        )
        sys.exit('Ошибка авторизации в VK.')

    timestamp = int(time.time())
    old_error_message = None
    sent_statuses = {}

    while True:
        try:
            response = get_api_answer(timestamp)
            homeworks = check_response(response)
            if not homeworks:
                logging.debug('В ответе нет новых статусов.')
            else:
                timestamp = process_homeworks(
                    vk, homeworks, response, timestamp, sent_statuses,
                )
        except Exception as error:
            message = f'Сбой в работе программы: {error}'
            logging.error(message)
            if message != old_error_message:
                with contextlib.suppress(Exception):
                    if send_message(vk, message):
                        old_error_message = message
        finally:
            time.sleep(RETRY_PERIOD)


if __name__ == '__main__':
    main()
