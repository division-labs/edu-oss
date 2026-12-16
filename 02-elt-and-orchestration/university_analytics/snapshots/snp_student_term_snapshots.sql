{% snapshot snp_student_term_snapshots %}

{{
    config(
        target_schema='snapshots',
        unique_key="person_id || '-' || career_id || '-' || term_code",
        strategy='timestamp',
        updated_at='updated_at'
    )
}}

SELECT * FROM {{ ref('stg_sis__term_records') }}

{% endsnapshot %}
