from django.urls import path
from . import views

app_name = 'learning_logs'

urlpatterns = [
    path('', views.index, name='index'),
    path('topics/', views.topics, name='topics'),
    path('topics/<int:topic_id>/', views.topic, name='topic'),
    path('new_topic/', views.new_topic, name='new_topic'),
    path('new_entry/<int:topic_id>/', views.new_entry, name='new_entry'),
    path('edit_entry/<int:entry_id>/', views.edit_entry, name='edit_entry'),
    path('delete_entry_ajax/<int:entry_id>/', views.delete_entry_ajax, name='delete_entry_ajax'),
    path('delete_topic_ajax/<int:topic_id>/', views.delete_topic_ajax, name='delete_topic_ajax'),
    path('ll.settings/', views.settings, name='settings'),
    path('dashboard/', views.dashboard, name='dashboard'),
    path('dashboard/chart.png', views.dashboard_chart, name='dashboard_chart'),
    path('ai_summary/', views.ai_summary, name='ai_summary'),
    path('ai_summary/stream/', views.ai_summary_stream, name='ai_summary_stream'),
    path("ai_summary/mentions/", views.ai_mentions, name="ai_mentions"),
    path("ai_summary/save-topic/", views.ai_save_topic, name="ai_save_topic"),
    path("ai_summary/tree.json", views.ai_tree_data, name="ai_tree_data"),
    path('search/', views.search, name='search'),
    path("dashboard/data.json", views.dashboard_data, name="dashboard_data"),
    path("spaces/", views.spaces_list, name="spaces_list"),
    path("spaces/start/", views.space_start, name="space_start"),
    path("spaces/<int:space_id>/", views.space_detail, name="space_detail"),
    path("spaces/<int:space_id>/update/", views.space_update, name="space_update"),
    path("spaces/<int:space_id>/topics/", views.space_create_topic, name="space_create_topic"),
    path("spaces/<int:space_id>/overwatch/", views.space_overwatch_check, name="space_overwatch_check"),
    path("spaces/<int:space_id>/delete/", views.space_delete, name="space_delete"),
    path("settings/delete-account/", views.delete_account, name="delete_account"),
    path("ai_summary/threads/<int:thread_id>/delete/", views.ai_chat_thread_delete, name="ai_chat_thread_delete"),
    path("whats-new/", views.whats_new, name="whats_new"),
    path("portal/", views.admin_portal, name="admin_portal"),
    path("portal/banner/toggle/", views.toggle_banner, name="toggle_banner"),
]