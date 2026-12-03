import os
import requests
import time
import csv
import datetime
import re
import json
import sqlite3
import html
import secrets
import click
from apiclient.discovery import build
from googleapiclient import errors
from db import init_db_command, get_db, query_db
from flask.cli import with_appcontext
import settings
import functions

def disable_notify_from(user_id):
    db = get_db()
    db.execute(
        "UPDATE user SET notify_token = null where id = ?",
        (user_id,),
    )
    db.commit()
    return 'Disabled notify'

def enable_notify_from(user_id):
    db = get_db()
    db.execute(
        "UPDATE user SET notify_token = 'enabled' where id = ?",
        (user_id,),
    )
    db.commit()
    return 'Enabled notify'

def check_channelid(channelid):
    return re.search('(UC[a-zA-Z0-9_-]+)',channelid)

def check_videoid(videoid):
    return re.search('([a-zA-Z0-9_-]{11})',videoid)

def name_to_id(name):
    new_channel_list = list()
    youtube = build('youtube', 'v3', developerKey=settings.YOUTUBE_KEY)
    try:
        response = youtube.channels().list(part='id', forUsername=name).execute() # Youtube APIへのリクエスト作成
        for item in response['items']:
            new_channel_list.append(item['id'])
        return new_channel_list
    except errors.HttpError as err:
        return {'error':err._get_reason()}

def handle_to_id(handle):
    youtube = build('youtube', 'v3', developerKey=settings.YOUTUBE_KEY)
    try:
        response = youtube.channels().list(part='id', forHandle=handle).execute() # Youtube APIへのリクエスト作成
        if len(response['items']):
            item = response['items'][0]
            return [item['id']]
        return []
    except errors.HttpError as err:
        return {'error':err._get_reason()}

def custom_to_id(name):
    youtube = build('youtube', 'v3', developerKey=settings.YOUTUBE_KEY)
    try:
        response = youtube.search().list(part='id', type='channel', q=name).execute() # Youtube APIへのリクエスト作成
        if len(response['items']):
            item = response['items'][0]
            return [item['id']['channelId']]
        return []
    except errors.HttpError as err:
        return {'error':err._get_reason()}

def deletechannel(channelid):
    if not query_db('select * from user_channel where channelid = ?',[channelid],True): # 使用しているユーザーがほかにいない
        db = get_db()
        try:
            db.execute("DELETE FROM channel where channelid = ?", (channelid,))
            db.execute("DELETE FROM channel_history where channelid = ?", (channelid,))
            db.execute("DELETE FROM channel_video where channelid = ?", (channelid,))
            db.execute("DELETE FROM video_waiting where channelid = ?", (channelid,))
            db.commit()
        except Exception:
            db.rollback()
            raise
        return True
    else:
        return False

def get_channel_videoids(channelid):
    """チャンネルに紐づく動画IDを video テーブルと channel_video の両方から集める。"""
    videoids = set()
    for video in query_db('select videoid from video where channelid = ?', [channelid]):
        videoids.add(video['videoid'])

    channel_video = query_db('select video from channel_video where channelid = ?', [channelid], True)
    if channel_video and channel_video['video']:
        try:
            videos = json.loads(channel_video['video'])
        except (TypeError, ValueError):
            videos = []
        for video in videos or []:
            if isinstance(video, dict) and video.get('videoId'):
                videoids.add(video['videoId'])
    return videoids

def get_channel_delete_counts(channelid):
    """管理者削除の確認画面に表示する影響範囲を返す。"""
    followers = query_db('select count(*) from user_channel where channelid = ?', [channelid], True)
    history = query_db('select count(*) from channel_history where channelid = ?', [channelid], True)
    return {
        'followers': int(followers[0]) if followers else 0,
        'history': int(history[0]) if history else 0,
        'videos': len(get_channel_videoids(channelid)),
    }

def delete_channel_completely(channelid):
    """管理者用: チャンネルと関連する履歴・動画・ユーザー登録をすべて削除する。"""
    counts = get_channel_delete_counts(channelid)
    videoids = list(get_channel_videoids(channelid))
    db = get_db()
    try:
        if videoids:
            placeholders = ','.join('?' for _ in videoids)
            params = tuple(videoids)
            db.execute('DELETE FROM user_video WHERE videoid IN ({})'.format(placeholders), params)
            db.execute('DELETE FROM video_history WHERE videoid IN ({})'.format(placeholders), params)
        counts['video_rows'] = db.execute(
            'DELETE FROM video WHERE channelid = ?', (channelid,)
        ).rowcount
        db.execute('DELETE FROM user_channel WHERE channelid = ?', (channelid,))
        db.execute('DELETE FROM channel_history WHERE channelid = ?', (channelid,))
        db.execute('DELETE FROM channel_video WHERE channelid = ?', (channelid,))
        db.execute('DELETE FROM video_waiting WHERE channelid = ?', (channelid,))
        db.execute('DELETE FROM channel WHERE channelid = ?', (channelid,))
        db.commit()
    except Exception:
        db.rollback()
        raise
    return counts

def send_line_push(to,messages):
    line_message_token = settings.LINE_MESSAGING_TOKEN
    line_message_api = 'https://api.line.me/v2/bot/message/push'
    headers = {'Authorization': f'Bearer {line_message_token}', 'Content-Type': f'application/json'}
    data = {'to':to, 'messages': messages}
    response = requests.post(line_message_api, headers = headers, data = json.dumps(data)) 
    return response   

def getChannelData(channelids): # Youtube Data APIチャンネル情報取得
    new_channel_list = list()
    n = 50
    for split_result in [channelids[idx:idx + n] for idx in range(0,len(channelids), n)]: # リストを50ずつ分割（長すぎると切れるため）
        ids = ','.join(split_result)
        youtube = build('youtube', 'v3', developerKey=settings.YOUTUBE_KEY)

        try:
            response = youtube.channels().list(
                    part='snippet,statistics',
                    id=ids,
                    maxResults=50
                ).execute() # Youtube APIへのリクエスト作成
            if response.get('items'):
                for item in response['items']:
                    id = item.get('id')
                    if item.get('snippet') and item.get('statistics'):
                        new_channel_list.append({
                            'channelid':id,
                            'title':item['snippet'].get('title'),
                            'publish_at':item['snippet'].get('publishedAt'),
                            'subscriberCount':item['statistics'].get('subscriberCount'),
                            'viewCount': item['statistics'].get('viewCount'),
                            'videoCount': item['statistics'].get('videoCount'),
                            'commentCount': item['statistics'].get('commentCount')
                        })
            
        except errors.HttpError as err:
            return {'error':err._get_reason()}

    return new_channel_list

def job(): # Youtube Data APIへアクセスする
    db = get_db()
    APIKEY = settings.YOUTUBE_KEY
    dataFinish = False
    start=0
    while dataFinish == False:
        idlines = query_db('select channelid from channel limit ?,50', [start])
        if not idlines:
            break
        start += 50
        idlist = list()
        for channel in idlines:
            idlist.append(channel['channelid'])
        ids = ','.join(idlist) # リストをコンマで結合して文字列

        youtube = build('youtube', 'v3', developerKey=APIKEY) # Youtube APIへアクセスするオブジェクト作成

        result = list() # 結果を入れるためのリスト
        new_channel_dict = {} # データ保存用の新たなリスト
        try:
            response = youtube.channels().list(
                    part='statistics',
                    id=ids,
                    maxResults=50
                ).execute() # Youtube APIへのリクエスト作成
        except errors.HttpError as err:
            # HTTPエラーが生じた場合は，エラーメッセージを表示。
            print('There was an error creating the model. Check the details:')
            print(err._get_reason())
            send_line_push(settings.LINE_ADMIN_ID,[{"type":"text","text":err._get_reason()}])
        if response.get('items'):
            for item in response['items']: # 帰ってきた結果をチャンネルごと処理
                id = item.get('id')
                # print(id)
                curdata = query_db('select * from channel where channelid = ?', [id], True)
                if curdata and item.get('statistics'): # 以前のデータが保存されているかどうか
                    subscriberCount = item['statistics'].get('subscriberCount')
                    viewCount = item['statistics'].get('viewCount')
                    videoCount = item['statistics'].get('videoCount')
                    commentCount = item['statistics'].get('commentCount')
                    subscriberChange = int(0 if subscriberCount is None else subscriberCount) - int(0 if curdata['subscriberCount'] is None else curdata['subscriberCount'])
                    viewChange = int(0 if viewCount is None else viewCount) - int(0 if curdata['viewCount'] is None else curdata['viewCount'])
                    videoChange = int(0 if videoCount is None else videoCount) - int(0 if curdata['videoCount'] is None else curdata['videoCount'])
                    commentChange = int(0 if commentCount is None else commentCount) - int(0 if curdata['commentCount'] is None else curdata['commentCount'])
                    #change = ('+' if change > 0 else '') + "{:,}".format(change) # プラスの場合は先頭に＋をつける
                else: # 以前のデータが保存されていなければ，増減値は「New」にする
                    subscriberChange = 0
                    viewChange = 0
                    videoChange = 0
                    commentChange = 0
                db.execute(
                        "UPDATE channel SET subscriberCount = ?,viewCount = ?,videoCount = ?,commentCount = ?,subscriberChange = ?,viewChange = ?,videoChange = ?,commentChange = ? WHERE channelid = ?",
                        (
                            subscriberCount,
                            viewCount,
                            videoCount,
                            commentCount,
                            subscriberChange,viewChange,videoChange,commentChange,id),
                )
                db.execute(
                        "INSERT INTO channel_history (channelid, date,subscriberCount,viewCount,videoCount,commentCount,subscriberChange,viewChange,videoChange,commentChange) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (
                            id,
                            datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                            subscriberCount,
                            viewCount,
                            videoCount,
                            commentCount,
                            subscriberChange,viewChange,videoChange,commentChange),
                )
                db.commit()
                # print(f'{subscriberCount},{viewCount},{videoCount},{commentCount},{subscriberChange},{viewChange},{videoChange},{commentChange}')
    idlines = query_db('select count(channelid) from channel',(),True)
    userlines = query_db('select count(id) from user',(),True)
    videolines = query_db('select count(videoid) from video',(),True)
    curdata = query_db('select * from site_history order by id desc limit 0,1', (), True)
    userCount = userlines[0]
    channelCount = idlines[0]
    videoCount = videolines[0]
    if curdata:
        userChange = userCount - curdata['userCount']
        channelChange = channelCount - curdata['channelCount']
        videoChange = videoCount - curdata['videoCount']
    else:
        userChange = 0
        channelChange = 0
        videoChange = 0
    db.execute(
                    "INSERT INTO site_history (date,userCount,channelCount,videoCount,userChange,channelChange,videoChange) VALUES(?,?,?,?,?,?,?)",
                    (
                        datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                        userCount,
                        channelCount,
                        videoCount,
                        userChange,
                        channelChange,
                        videoChange
                    ),
                )
    db.commit()
    return f'Channel Count: {channelCount:,d} ({str(change_format(channelChange))}) User Count: {userCount:,d} ({str(change_format(userChange))}) Video Count: {videoCount:,d} ({str(change_format(videoChange))})'


def generate_ntfy_topic():
    return 'ytc-' + secrets.token_urlsafe(12).replace('=', '').lower()

def get_user_notifications(user_id):
    return query_db(
        'select * from user_notification where userid = ? order by type',
        [user_id],
    )

def save_user_notification(user_id, notification_type, target, enabled):
    db = get_db()
    now = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    existing = query_db(
        'select * from user_notification where userid = ? and type = ?',
        [user_id, notification_type], True,
    )
    if existing:
        db.execute(
            'update user_notification set target = ?, enabled = ?, last_error = null, updated_at = ? where id = ?',
            (target, 1 if enabled else 0, now, existing['id']),
        )
    else:
        db.execute(
            'insert into user_notification (userid, type, target, enabled, created_at, updated_at) values (?,?,?,?,?,?)',
            (user_id, notification_type, target, 1 if enabled else 0, now, now),
        )
    db.commit()

def delete_user_notification(user_id, notification_type):
    db = get_db()
    db.execute(
        'delete from user_notification where userid = ? and type = ?',
        (user_id, notification_type),
    )
    db.commit()

def _int_or_zero(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0

def format_channel_line(channel):
    return (
        (channel['title'] or '') +
        ' 🔔: ' + functions.human_format(_int_or_zero(channel['subscriberCount'])) +
        ' (' + change_format(_int_or_zero(channel['subscriberChange'])) + ')' +
        ' 👀: ' + functions.human_format(_int_or_zero(channel['viewCount'])) +
        ' (' + change_format(_int_or_zero(channel['viewChange'])) + ')' +
        ' 🎞: ' + functions.human_format(_int_or_zero(channel['videoCount'])) +
        ' (' + change_format(_int_or_zero(channel['videoChange'])) + ')'
    )

def format_video_line(video):
    return (
        (video['title'] or '')[:15] +
        ' 👀: ' + functions.human_format(_int_or_zero(video['viewCount'])) +
        ' (' + change_format(_int_or_zero(video['viewChange'])) + ')' +
        ' 👍: ' + functions.human_format(_int_or_zero(video['likeCount'])) +
        ' (' + change_format(_int_or_zero(video['likeChange'])) + ')' +
        ' 👎: ' + functions.human_format(_int_or_zero(video['dislikeCount'])) +
        ' (' + change_format(_int_or_zero(video['dislikeChange'])) + ')' +
        ' 💬: ' + functions.human_format(_int_or_zero(video['commentCount'])) +
        ' (' + change_format(_int_or_zero(video['commentChange'])) + ')'
    )

def build_digest(user_id, categories):
    channels = list()
    if 'channel' in categories:
        for channel in query_db(
            'select user_channel.channelid,channel.title,channel.publish_at,channel.subscriberCount,channel.viewCount,channel.videoCount,channel.commentCount,channel.subscriberChange,channel.viewChange,channel.videoChange,channel.commentChange from user_channel left outer join channel on user_channel.channelid = channel.channelid where user_channel.userid = ?',
            [user_id],
        ):
            channels.append(dict(channel))

    videos = list()
    if 'video' in categories:
        for video in query_db(
            'select user_video.videoid,video.title,video.publish_at,video.duration,video.viewCount,video.likeCount,video.dislikeCount,video.commentCount,video.viewChange,video.likeChange,video.dislikeChange,video.commentChange from user_video left outer join video on user_video.videoid = video.videoid where user_video.userid = ?',
            [user_id],
        ):
            videos.append(dict(video))

    return {'channels': channels, 'videos': videos}

def build_email_content(digest):
    date = datetime.datetime.now().strftime('%Y-%m-%d')
    subject = 'Youtube Checker daily report - ' + date
    text_lines = ['Youtube Checker daily report (' + date + ')', '']

    if digest['channels']:
        text_lines.append('Channels')
        text_lines.extend(format_channel_line(channel) for channel in digest['channels'])
        text_lines.append('')
    if digest['videos']:
        text_lines.append('Videos')
        text_lines.extend(format_video_line(video) for video in digest['videos'])
        text_lines.append('')
    text_lines.append('Open: ' + settings.SITE_URL + '/channellist')
    text_lines.append('Settings: ' + settings.SITE_URL + '/account/notify')
    text = '\n'.join(text_lines)

    html_parts = [
        '<h2>Youtube Checker daily report</h2>',
        '<p>' + html.escape(date) + '</p>',
    ]
    if digest['channels']:
        html_parts.append(
            '<h3>Channels</h3>'
            '<table border="1" cellpadding="4" cellspacing="0">'
            '<tr><th>Channel</th><th>Subscriber</th><th>View</th><th>Video</th></tr>'
        )
        for channel in digest['channels']:
            html_parts.append(
                '<tr><td>{}</td><td>{} ({})</td><td>{} ({})</td><td>{} ({})</td></tr>'.format(
                    html.escape(str(channel['title'] or '')),
                    functions.human_format(_int_or_zero(channel['subscriberCount'])),
                    html.escape(change_format(_int_or_zero(channel['subscriberChange']))),
                    functions.human_format(_int_or_zero(channel['viewCount'])),
                    html.escape(change_format(_int_or_zero(channel['viewChange']))),
                    functions.human_format(_int_or_zero(channel['videoCount'])),
                    html.escape(change_format(_int_or_zero(channel['videoChange']))),
                )
            )
        html_parts.append('</table>')
    if digest['videos']:
        html_parts.append(
            '<h3>Videos</h3>'
            '<table border="1" cellpadding="4" cellspacing="0">'
            '<tr><th>Video</th><th>View</th><th>Like</th><th>Comment</th></tr>'
        )
        for video in digest['videos']:
            html_parts.append(
                '<tr><td>{}</td><td>{} ({})</td><td>{} ({})</td><td>{} ({})</td></tr>'.format(
                    html.escape(str(video['title'] or '')),
                    functions.human_format(_int_or_zero(video['viewCount'])),
                    html.escape(change_format(_int_or_zero(video['viewChange']))),
                    functions.human_format(_int_or_zero(video['likeCount'])),
                    html.escape(change_format(_int_or_zero(video['likeChange']))),
                    functions.human_format(_int_or_zero(video['commentCount'])),
                    html.escape(change_format(_int_or_zero(video['commentChange']))),
                )
            )
        html_parts.append('</table>')
    html_parts.append(
        '<p><a href="{}">Open Youtube Checker</a></p>'.format(
            html.escape(settings.SITE_URL + '/channellist')
        )
    )
    return subject, text, ''.join(html_parts)

def build_ntfy_content(digest):
    date = datetime.datetime.now().strftime('%Y-%m-%d')
    title = 'Youtube Checker daily report ' + date
    lines = list()

    for channel in digest['channels'][:5]:
        lines.append(
            (channel['title'] or '') + ': 🔔 ' +
            functions.human_format(_int_or_zero(channel['subscriberCount'])) +
            ' (' + change_format(_int_or_zero(channel['subscriberChange'])) + ')'
        )
    if len(digest['channels']) > 5:
        lines.append('...and {} more channels'.format(len(digest['channels']) - 5))

    if not digest['channels']:
        for video in digest['videos'][:5]:
            lines.append(
                (video['title'] or '')[:20] + ': 👀 ' +
                functions.human_format(_int_or_zero(video['viewCount'])) +
                ' (' + change_format(_int_or_zero(video['viewChange'])) + ')'
            )
        if len(digest['videos']) > 5:
            lines.append('...and {} more videos'.format(len(digest['videos']) - 5))
    elif digest['videos']:
        lines.append('Videos: {} updated'.format(len(digest['videos'])))

    lines.append('Open: ' + settings.SITE_URL + '/channellist')
    message = '\n'.join(lines)
    if len(message.encode('utf-8')) > 3900:
        message = message.encode('utf-8')[:3900].decode('utf-8', 'ignore')
    return title, message

def send_resend_email(to, subject, text, html_body):
    if not settings.RESEND_API_KEY:
        raise RuntimeError('RESEND_API_KEY is not set')

    response = requests.post(
        'https://api.resend.com/emails',
        headers={
            'Authorization': 'Bearer ' + settings.RESEND_API_KEY,
            'Content-Type': 'application/json',
        },
        json={
            'from': settings.NOTIFY_FROM,
            'to': [to],
            'subject': subject,
            'text': text,
            'html': html_body,
        },
        timeout=20,
    )
    if response.status_code >= 400:
        raise RuntimeError('Resend error {}: {}'.format(response.status_code, response.text[:300]))
    return response

def send_ntfy(topic, title, message):
    response = requests.post(
        settings.NTFY_BASE_URL + '/' + topic,
        data=message.encode('utf-8'),
        headers={
            'Title': title,
            'Click': settings.SITE_URL + '/channellist',
            'Tags': 'chart_with_upwards_trend',
            'Content-Type': 'text/plain; charset=utf-8',
        },
        timeout=15,
    )
    if response.status_code >= 400:
        raise RuntimeError('ntfy error {}: {}'.format(response.status_code, response.text[:300]))
    return response

def send_test_notification(notification_type, target):
    now = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    if notification_type == 'email':
        subject = 'Youtube Checker test notification'
        text = 'This is a test notification from Youtube Checker at ' + now + '.'
        html_body = '<p>This is a test notification from Youtube Checker at ' + html.escape(now) + '.</p>'
        return send_resend_email(target, subject, text, html_body)
    if notification_type == 'ntfy':
        return send_ntfy(
            target,
            'Youtube Checker test',
            'This is a test notification from Youtube Checker at ' + now + '.',
        )
    raise ValueError('Unknown notification type')

def send_notify_to_user(user_id, categories=('channel', 'video'), manual=False):
    """設定済みの配信先へ通知する。manual=True は一時停止中でも送る。"""
    destinations = query_db(
        'select * from user_notification where userid = ? and enabled = 1',
        [user_id],
    )
    if not destinations:
        if manual:
            return {'sent': [], 'errors': ['No notification destinations are configured.']}
        return {'sent': [], 'errors': []}

    if not manual:
        user = query_db('select notify_token from user where id = ?', [user_id], True)
        if not user or user['notify_token'] != 'enabled':
            return {'sent': [], 'errors': []}

    digest = build_digest(user_id, categories)
    if not digest['channels'] and not digest['videos']:
        if manual:
            return {'sent': [], 'errors': ['No channels or videos to notify.']}
        return {'sent': [], 'errors': []}

    destination_types = set(destination['type'] for destination in destinations)
    email_content = build_email_content(digest) if 'email' in destination_types else None
    ntfy_content = build_ntfy_content(digest) if 'ntfy' in destination_types else None
    today = datetime.datetime.now().strftime('%Y-%m-%d')
    now = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    db = get_db()
    result = {'sent': [], 'errors': []}

    for destination in destinations:
        if not manual and destination['last_sent_at'] and destination['last_sent_at'][:10] == today:
            continue

        try:
            if destination['type'] == 'email':
                send_resend_email(destination['target'], *email_content)
            elif destination['type'] == 'ntfy':
                send_ntfy(destination['target'], *ntfy_content)
            else:
                raise RuntimeError('Unknown notification type: ' + str(destination['type']))

            if manual:
                db.execute(
                    'update user_notification set last_error = null, updated_at = ? where id = ?',
                    (now, destination['id']),
                )
            else:
                db.execute(
                    'update user_notification set last_sent_at = ?, last_error = null, updated_at = ? where id = ?',
                    (now, now, destination['id']),
                )
            result['sent'].append(destination['type'])
        except Exception as err:
            message = str(err)[:500]
            db.execute(
                'update user_notification set last_error = ?, updated_at = ? where id = ?',
                (message, now, destination['id']),
            )
            result['errors'].append('{}: {}'.format(destination['type'], message))

    db.commit()
    return result

def send_notify_each_user():
    lock_file = None
    fcntl_module = None
    try:
        import fcntl as fcntl_module
        lock_path = os.path.join(os.path.dirname(__file__), 'log', 'notify.lock')
        os.makedirs(os.path.dirname(lock_path), exist_ok=True)
        lock_file = open(lock_path, 'w')
        try:
            fcntl_module.flock(lock_file, fcntl_module.LOCK_EX | fcntl_module.LOCK_NB)
        except BlockingIOError:
            lock_file.close()
            print('Notification job is already running.')
            return
    except ImportError:
        fcntl_module = None
    except Exception as err:
        if lock_file:
            lock_file.close()
        print('Could not acquire notification lock: ' + str(err))
        return

    try:
        nowtime = datetime.datetime.now().strftime('%H%M')
        for user in query_db('select id from user where push_time = ? and notify_token = ?', [nowtime, 'enabled']):
            try:
                result = send_notify_to_user(user['id'], ['channel', 'video'], manual=False)
            except Exception as err:
                print('Notify error for {}: {}'.format(user['id'], str(err)[:500]))
                continue
            if result['sent']:
                print('Sent notify to {} ({})'.format(user['id'], ', '.join(result['sent'])))
                if 'email' in result['sent']:
                    time.sleep(0.6)  # keep below Resend's default rate limit
            for error in result['errors']:
                print('Notify error for {}: {}'.format(user['id'], error))
        print('finished at ' + nowtime)
    finally:
        if lock_file and fcntl_module:
            fcntl_module.flock(lock_file, fcntl_module.LOCK_UN)
            lock_file.close()

def change_format(change):
    change = ('+' if change > 0 else ('±' if change == 0 else '')) + "{:,}".format(change) # プラスの場合は先頭に＋をつける
    return change

def getChannelUploads(channelids): # Youtube Data APIチャンネル　アップロード画像のプレイリスト取得
    new_channel_list = list()
    n = 50
    for split_result in [channelids[idx:idx + n] for idx in range(0,len(channelids), n)]: # リストを50ずつ分割（長すぎると切れるため）
        ids = ','.join(split_result)
        youtube = build('youtube', 'v3', developerKey=settings.YOUTUBE_KEY)
        # print(ids)
        try:
            response = youtube.channels().list(
                    part='id,contentDetails',
                    id=ids,
                    maxResults=50
                ).execute() # Youtube APIへのリクエスト作成
            if response.get('items'):
                for item in response['items']:
                    id = item.get('id')
                    # print(item)
                    if item.get('contentDetails'):
                        contentDetails = item.get('contentDetails')
                        if contentDetails.get('relatedPlaylists'):
                            new_channel_list.append({
                                'channelid':id,
                                'uploads':contentDetails.get('relatedPlaylists').get('uploads'),
                            })
            
        except errors.HttpError as err:
            return {'error':err._get_reason(),'errorDetail':'function getChannelUploads'}

    new_uploads = list()
    for playlist in new_channel_list:
        if playlist.get('uploads'):
            videos = getVideosFromPlaylist(playlist.get('uploads'))
            if isinstance(videos, dict) and videos.get('error'):
                return videos
            else:
                new_uploads.append({
                    'channelid':playlist.get('channelid'),
                    'videos':videos,
                })

    return new_uploads

def getVideosFromPlaylist(playlistUrl): # Youtube Data APIでプレイリストに含まれる動画情報を取得
    new_video_list = list()
    youtube = build('youtube', 'v3', developerKey=settings.YOUTUBE_KEY)
    try:
        playlistitems_list_request = youtube.playlistItems().list(
                part='snippet',
                playlistId=playlistUrl,
                maxResults=50
            ) # Youtube APIへのリクエスト作成
        while playlistitems_list_request:
            playlistitems_list_response = playlistitems_list_request.execute()
            if playlistitems_list_response.get('items'):
                temp_video_ids = list()
                for item in playlistitems_list_response['items']:
                    if item.get('snippet'):
                        if item.get('snippet').get('resourceId'):
                            if item.get('snippet').get('resourceId').get('videoId'):
                                videoId = item.get('snippet').get('resourceId').get('videoId')
                                temp_video_ids.append(videoId)
                videoDetails = getVideoDetails(temp_video_ids)
                if isinstance(videoDetails, dict) and videoDetails.get('error'):
                    return videoDetails
                else:
                    for videoDetail in videoDetails:
                        new_video_list.append({
                            'videoId':videoDetail.get('videoId'),
                            'detail':videoDetail,
                        })
            playlistitems_list_request = youtube.playlistItems().list_next(playlistitems_list_request, playlistitems_list_response)

        
    except errors.HttpError as err:
        return {'error':err._get_reason(),'errorDetail':'function getVideosFromPlaylist, playlistUrl:'+playlistUrl}
    
    return new_video_list

def getVideoDetails(videoIds): # Youtube Data APIで動画情報を取得
    new_video_list = list()
    n = 50
    for split_result in [videoIds[idx:idx + n] for idx in range(0,len(videoIds), n)]: # リストを50ずつ分割（長すぎると切れるため）
        ids = ','.join(split_result)
        youtube = build('youtube', 'v3', developerKey=settings.YOUTUBE_KEY)

        try:
            response = youtube.videos().list(
                    part='id,snippet,contentDetails,statistics',
                    id=ids
                ).execute() # Youtube APIへのリクエスト作成
            if response.get('items'):
                for item in response['items']:
                    new_video = {
                        'videoId': item.get('id'),
                    }
                    if item.get('snippet'):
                        new_video['snippet'] = item.get('snippet')
                    if item.get('statistics'):
                        new_video['statistics'] = item.get('statistics')
                    if item.get('contentDetails'):
                        new_video['contentDetails'] = item.get('contentDetails')
                    new_video_list.append(new_video)
        
        except errors.HttpError as err:
            return {'error':err._get_reason(),'errorDetail':'function getVideoDetails, videoID:'+videoId}

    return new_video_list

def updateVideosJob(): # ビデオの情報を更新する
    db = get_db()
    dataFinish = False
    start=0
    while dataFinish == False:
        idlines = query_db('select videoid from video limit ?,50', [start])
        if not idlines:
            break
        start += 50
        idlist = list()
        for video in idlines:
            idlist.append(video['videoid'])
        ids = ','.join(idlist) # リストをコンマで結合して文字列

        youtube = build('youtube', 'v3', developerKey=settings.YOUTUBE_KEY) # Youtube APIへアクセスするオブジェクト作成

        try:
            response = youtube.videos().list(
                    part='id,snippet,statistics',
                    id=ids
                ).execute() # Youtube APIへのリクエスト作成
        except errors.HttpError as err:
            # HTTPエラーが生じた場合は，エラーメッセージを表示。
            print('There was an error creating the model. Check the details:')
            print(err._get_reason())
            send_line_push(settings.LINE_ADMIN_ID,[{"type":"text","text":err._get_reason()}])
        if response.get('items'):
            for item in response['items']: # 帰ってきた結果をチャンネルごと処理
                id = item.get('id')
                # print(id)

                curdata = query_db('select * from video where videoid = ?', [id], True)
                if item.get('statistics') and item.get('snippet'):
                    likeCount = item['statistics'].get('likeCount')
                    viewCount = item['statistics'].get('viewCount')
                    dislikeCount = item['statistics'].get('dislikeCount')
                    commentCount = item['statistics'].get('commentCount')

                    if curdata and item.get('statistics') and item.get('snippet'): # 以前のデータが保存されているかどうか
                        likeChange = int(0 if likeCount is None else likeCount) - int(0 if curdata['likeCount'] is None else curdata['likeCount'])
                        viewChange = int(0 if viewCount is None else viewCount) - int(0 if curdata['viewCount'] is None else curdata['viewCount'])
                        dislikeChange = int(0 if dislikeCount is None else dislikeCount) - int(0 if curdata['dislikeCount'] is None else curdata['dislikeCount'])
                        commentChange = int(0 if commentCount is None else commentCount) - int(0 if curdata['commentCount'] is None else curdata['commentCount'])
                        #change = ('+' if change > 0 else '') + "{:,}".format(change) # プラスの場合は先頭に＋をつける
                    else: # 以前のデータが保存されていなければ，増減値は「New」にする
                        likeChange = 0
                        viewChange = 0
                        dislikeChange = 0
                        commentChange = 0
                
                    queryData = {
                        'videoid': id,
                        'title': item.get('snippet').get('title'), 
                        'description': item.get('snippet').get('description'), 
                        'viewCount': viewCount, 
                        'likeCount': likeCount, 
                        'dislikeCount': dislikeCount, 
                        'commentCount': commentCount, 
                        'viewChange': viewChange, 
                        'likeChange': likeChange, 
                        'dislikeChange': dislikeChange, 
                        'commentChange': commentChange, 
                        'lastUpdate': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                    }
                    db.execute(
                            "UPDATE video SET title = :title, description = :description, likeCount = :likeCount, viewCount = :viewCount, dislikeCount = :dislikeCount, commentCount = :commentCount, likeChange = :likeChange, viewChange = :viewChange, dislikeChange = :dislikeChange, commentChange = :commentChange, lastUpdate = :lastUpdate WHERE videoid = :videoid",
                            queryData
                    )
                    db.execute(
                            "INSERT INTO video_history (videoid, date,likeCount,viewCount,dislikeCount,commentCount,likeChange,viewChange,dislikeChange,commentChange) VALUES(:videoid,:lastUpdate,:likeCount,:viewCount,:dislikeCount,:commentCount,:likeChange,:viewChange,:dislikeChange,:commentChange)",
                            queryData,
                    )
                    db.commit()
                    # print(f'{viewCount},{likeCount},{dislikeCount},{commentCount},{viewChange},{likeChange},{dislikeChange},{commentChange}')
    idlines = query_db('select count(videoid) from video',(),True)
    return f'Video Count: {idlines[0]:,d}'