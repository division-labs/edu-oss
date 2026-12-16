{% snapshot snp_financial_aid_snapshots %}

{{
    config(
        target_schema='snapshots',
        unique_key="person_id || '-' || aid_year || '-' || fund_code",
        strategy='check',
        check_cols=['offered_amount', 'accepted_amount', 'disbursed_amount', 'cancelled_amount', 'aid_status_code']
    )
}}

SELECT * FROM {{ ref('stg_sis__financial_aid') }}

{% endsnapshot %}
